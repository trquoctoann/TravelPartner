"""Authoritative R1.2-B2 Sync v3 command handlers (all 17 execution/booking/lodging/checklist ops).

Pure application-layer orchestration (zero FastAPI, Pydantic, SQLAlchemy, or platform imports).
Enforces:
- Single normalized authority (`public.bookings`, `public.schedule_items`) with server-derived
  `trip_plans.{bookings_json, schedule_items_json}` projections.
- Consistent lock ordering (`Trip -> TripPlan FOR UPDATE`) for plan-coupled mutations and
  decoupled row-level locking for manual checklist mutations.
- Plan-coupled vs execution-only revision rules.
- Full B1 preview/apply staleness verification (`409 REPREVIEW_REQUIRED` with fresh signed
  `impact_preview` and `server_bundle`).
- Finance `BudgetBookingCommitment` anti-double-counting (`AC-07.7`) and cancel fallback.
- Fail-closed booking confirmation ref protection (`BookingRefProtector`).
- Transactional generation-aware outbox superseding/scheduling (`ADR-007`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from travel_partner.core.auth import Principal
from travel_partner.core.canonical_json import compute_sha256_hex
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.outbox_keys import (
    build_notification_dedup_key,
    is_future_milestone,
)
from travel_partner.core.ports import (
    BookingRefProtector,
    OutboxMessageInput,
    RedactingBookingRefProtector,
)
from travel_partner.core.preview_tokens import (
    DEFAULT_PREVIEW_TTL_SECONDS,
    PreviewTokenClaims,
    PreviewTokenKind,
    PreviewTokenSigner,
)
from travel_partner.modules.execution.application.ports import DuplicateChecklistIdentifierError
from travel_partner.modules.execution.domain.entities import (
    ChecklistPhase,
    ChecklistStatus,
    StoredChecklistItem,
)
from travel_partner.modules.exploration.domain.entities import (
    BookingTargetKind,
    RouteInvariantError,
    ScheduleFixity,
    TripState,
)
from travel_partner.modules.finance.domain.budget import (
    BudgetBookingCommitment,
    CostCategory,
    CostLevel,
    update_forecast_estimates,
    upsert_booking_commitment,
)
from travel_partner.modules.finance.domain.money import (
    CURRENCY_REGISTRY_VERSION,
    FxRateSnapshot,
    Money,
    MoneyDomainError,
    convert_money,
)
from travel_partner.modules.finance.domain.records import (
    StoredBudgetBookingCommitment,
    StoredBudgetEstimateItem,
    StoredForecastRevisionSnapshot,
    StoredFxRateSnapshot,
    StoredTripBudgetState,
)
from travel_partner.modules.itinerary.application.execution_adapter import (
    apply_b1_context_to_stored_items,
    apply_day_trip_return_window_to_preview,
    build_authoritative_execution_context,
    day_trip_return_cutoff_minute,
    evaluate_day_trip_return_window,
    find_day_trip_return_window_violations,
    map_execution_domain_error,
    parse_disruption_recovery_request,
    parse_manual_opening_overrides,
    parse_manual_place_availabilities,
    parse_manual_travel_estimates,
    parse_ripple_shift_request,
    parse_transport_switch_request,
    validate_day_trip_scope_for_plan,
)
from travel_partner.modules.itinerary.application.ports import (
    DuplicateBookingIdentifierError,
    DuplicateLodgingIdentifierError,
    DuplicateScheduleItemIdentifierError,
)
from travel_partner.modules.itinerary.domain.entities import assert_plan_invariants
from travel_partner.modules.itinerary.domain.execution_conflicts import (
    evaluate_schedule_conflicts,
)
from travel_partner.modules.itinerary.domain.execution_transforms import (
    DisruptionRecoveryPreview,
    RippleShiftPreview,
    TransportSwitchPreview,
    TransportSwitchRequest,
    apply_disruption_recovery,
    apply_ripple_shift,
    apply_transport_switch,
    preview_disruption_recovery_with_context,
    preview_ripple_shift_with_context,
    preview_transport_switch_with_context,
)
from travel_partner.modules.itinerary.domain.execution_types import (
    EXECUTION_RULE_SET_VERSION,
    MAX_SCHEDULE_ITEMS_PER_TRIP,
    ExecutionDomainError,
    parse_local_time_strict,
    parse_utc_instant_strict,
)
from travel_partner.modules.itinerary.domain.records import (
    ScheduleExecutionStatus,
    ScheduleItemKind,
    StoredBooking,
    StoredDayTripDestination,
    StoredNeedsReviewEntry,
    StoredScheduleItem,
    StoredTripLodging,
    StoredTripPlan,
    deterministic_schedule_item_uuid,
)
from travel_partner.modules.itinerary.domain.temporal import (
    DEFAULT_TZ_PROVIDER,
    TzProvider,
)
from travel_partner.modules.places.domain.entities import (
    LegAssignmentStatus,
    StoredPlace,
    WishlistPriority,
)
from travel_partner.modules.sync.application.ports import SyncIdempotentOutput, SyncUnitOfWork
from travel_partner.modules.sync.application.r1_1_handlers import CommandExecutionContext
from travel_partner.modules.sync.application.r1_2_b2_codec import (
    ResolvedTemporalFields,
    b2_val_err,
    checklist_due_milestone_utc,
    resolve_temporal_fields,
)
from travel_partner.modules.sync.application.r1_2_b3_hooks import cancel_plan_tzdb_outbox
from travel_partner.modules.sync.domain.entities import (
    AffectedEntityAck,
    SyncChangeType,
    SyncCommandType,
)
from travel_partner.modules.trips.domain.entities import Trip, TripStatus, format_utc_iso

_HARD_BOOKING_PROTECTED_PATCH_FIELDS: frozenset[str] = frozenset(
    {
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
    }
)
_EXECUTION_ONLY_PATCH_FIELDS: frozenset[str] = frozenset({"dismissed_warnings", "notes"})


def _plan_revision_id(plan_id: UUID, revision: int) -> str:
    return f"plan:{plan_id}:rev:{revision}"


def _build_b2_server_bundle(
    *,
    trip: Trip,
    plan: StoredTripPlan | None = None,
    budget: StoredTripBudgetState | None = None,
    bookings: list[StoredBooking] | None = None,
    schedule_items: list[StoredScheduleItem] | None = None,
) -> dict[str, Any]:
    bundle: dict[str, Any] = {
        "trip": trip.to_sync_dto(),
        "trip_plan": plan.to_sync_dto() if plan is not None else None,
        "trip_budget": budget.to_sync_dto() if budget is not None else None,
    }
    if bookings is not None:
        bundle["bookings"] = [bk.to_sync_dto() for bk in bookings]
    if schedule_items is not None:
        bundle["schedule_items"] = [it.to_sync_dto() for it in schedule_items]
    return bundle


def _build_b2_output(
    *,
    operation_id: str,
    primary_entity_type: str,
    primary_entity_id: UUID,
    trip: Trip,
    primary_version: int,
    primary_deleted_at: datetime | None,
    affected: list[AffectedEntityAck],
    now: datetime,
    status_code: int,
    ctx: CommandExecutionContext,
) -> SyncIdempotentOutput:
    ctx.trip = trip
    ctx.affected_entities = affected
    highest_seq = max(item.change_seq for item in affected)
    return SyncIdempotentOutput(
        status_code=status_code,
        response_payload={
            "operation_id": operation_id,
            "entity_type": primary_entity_type,
            "entity_id": str(primary_entity_id),
            "trip_id": str(trip.id),
            "scope_id": trip.scope_id,
            "version": primary_version,
            "change_seq": highest_seq,
            "deleted_at": (
                format_utc_iso(primary_deleted_at) if primary_deleted_at is not None else None
            ),
            "applied_at": format_utc_iso(now),
            "affected_entities": [item.to_idempotency_metadata() for item in affected],
        },
    )


async def _emit_change(
    domain_uow: SyncUnitOfWork,
    *,
    scope_id: str,
    entity_type: str,
    entity_id: UUID,
    change_type: SyncChangeType,
    entity_version: int,
    operation_id: str,
    payload_dto: dict[str, Any],
    deleted_at: datetime | None,
    now: datetime,
) -> AffectedEntityAck:
    change = await domain_uow.sync.append_sync_change(
        scope_id=scope_id,
        entity_type=entity_type,
        entity_id=entity_id,
        change_type=change_type.value,
        entity_version=entity_version,
        origin_operation_id=operation_id,
        payload_json=payload_dto,
        occurred_at=now,
    )
    if entity_type == "trip_plan":
        await cancel_plan_tzdb_outbox(domain_uow, plan_id=entity_id)
    return AffectedEntityAck(
        entity_type=entity_type,
        entity_id=entity_id,
        scope_id=scope_id,
        committed_version=entity_version,
        change_seq=change.change_seq,
        deleted_at=deleted_at,
        snapshot=payload_dto,
    )


async def _lock_trip_and_plan(
    domain_uow: SyncUnitOfWork,
    *,
    trip_id: UUID,
    expected_plan_id: UUID | None = None,
) -> tuple[Trip, StoredTripPlan]:
    """Acquire consistent `Trip -> TripPlan FOR UPDATE` locks and verify active PLANNING/ACTIVE."""
    trip = await domain_uow.sync.get_trip_for_update(trip_id=trip_id)
    if trip is None:
        raise AppError(code=ErrorCode.NOT_FOUND, detail="The requested trip was not found.")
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
    if trip.status not in {TripStatus.PLANNING, TripStatus.ACTIVE}:
        raise b2_val_err(
            "body.entity_id",
            "value_error",
            "Execution command requires a trip in PLANNING or ACTIVE state.",
            blocking_reasons=["TRIP_NOT_IN_PLANNING_OR_ACTIVE_STATE"],
        )
    plan = await domain_uow.itinerary.get_plan_by_trip_id_for_update(trip_id=trip.id)
    if plan is None:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            detail="No finalized plan exists for this trip yet.",
        )
    if expected_plan_id is not None and plan.id != expected_plan_id:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            detail="The requested trip plan was not found for this trip.",
        )
    return trip, plan


def _check_expected_plan_revision(
    *,
    expected_versions: Mapping[str, int],
    trip: Trip,
    plan: StoredTripPlan,
    budget: StoredTripBudgetState | None = None,
) -> None:
    exp_rev = expected_versions.get("plan_revision")
    if exp_rev is not None and exp_rev != plan.plan_revision:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="TripPlan revision changed; refresh and retry.",
            extensions={
                "conflict_entity_type": "trip_plan",
                "conflict_entity_id": str(plan.id),
                "server_version": plan.plan_revision,
                "current_plan_revision": plan.plan_revision,
                "server_bundle": _build_b2_server_bundle(trip=trip, plan=plan, budget=budget),
            },
        )


def _is_active_scheduled_visit_for_wishlist(item: StoredScheduleItem) -> bool:
    """Return True iff an active schedule item still occupies a scheduled visit on a leg."""
    return (
        item.deleted_at is None
        and item.place_id is not None
        and item.leg_key is not None
        and item.plan_status in ("SCHEDULED", "NEEDS_REVIEW")
        and item.execution_status != "SKIPPED"
    )


async def _reconcile_wishlist_assignments(
    domain_uow: SyncUnitOfWork,
    *,
    trip: Trip,
    plan_id: UUID,
    touched_scopes: set[tuple[UUID, str]],
    backup_intent_scopes: set[tuple[UUID, str]],
    operation_id: str,
    now: datetime,
    affected: list[AffectedEntityAck],
) -> None:
    """Derive affected wishlist leg assignments from surviving active schedule items atomically.

    Preserves unrelated visits and shared Place rows, updates each touched TripWishlistItem at
    most once per command, and applies BACKUP priority only when backup intent is explicitly
    requested and no surviving active visit remains on that leg.
    """
    if not touched_scopes:
        return
    active_items = await domain_uow.itinerary.list_schedule_items_for_plan(plan_id=plan_id)
    surviving_scopes: set[tuple[UUID, str]] = {
        (it.place_id, it.leg_key)
        for it in active_items
        if _is_active_scheduled_visit_for_wishlist(it)
        and it.place_id is not None
        and it.leg_key is not None
    }
    legs_by_place: dict[UUID, set[str]] = {}
    for pid, lk in touched_scopes:
        legs_by_place.setdefault(pid, set()).add(lk)

    for place_id in sorted(legs_by_place.keys(), key=str):
        wl = await domain_uow.places.get_active_wishlist_item_for_trip_place(
            trip_id=trip.id,
            place_id=place_id,
        )
        if wl is None:
            continue
        assignments: dict[str, LegAssignmentStatus] = dict(wl.leg_assignments)
        new_priority: WishlistPriority = wl.priority
        changed = False
        for leg_key in sorted(legs_by_place[place_id]):
            has_surviving = (place_id, leg_key) in surviving_scopes
            if has_surviving:
                if assignments.get(leg_key) != "SCHEDULED":
                    assignments[leg_key] = "SCHEDULED"
                    changed = True
            else:
                has_backup_intent = (place_id, leg_key) in backup_intent_scopes
                if leg_key in assignments:
                    if assignments[leg_key] != "UNSCHEDULED":
                        assignments[leg_key] = "UNSCHEDULED"
                        changed = True
                elif has_backup_intent:
                    assignments[leg_key] = "UNSCHEDULED"
                    changed = True
                if has_backup_intent and new_priority != "BACKUP":
                    new_priority = "BACKUP"
                    changed = True
        if not changed:
            continue
        updated_wl = replace(
            wl,
            priority=new_priority,
            leg_assignments=tuple(sorted(assignments.items())),
            version=wl.version + 1,
            updated_at=now,
        )
        persisted_wl = await domain_uow.places.update_wishlist_item(updated_wl)
        affected.append(
            await _emit_change(
                domain_uow,
                scope_id=trip.scope_id,
                entity_type="wishlist_item",
                entity_id=persisted_wl.id,
                change_type=SyncChangeType.UPSERT,
                entity_version=persisted_wl.version,
                operation_id=operation_id,
                payload_dto=persisted_wl.to_sync_dto(),
                deleted_at=None,
                now=now,
            )
        )


def _segment_transport_estimate_key(from_item_id: str, to_item_id: str) -> str:
    """Build a deterministic <=64-char budget estimate_key for a switched transport segment."""
    digest = compute_sha256_hex(f"{from_item_id}->{to_item_id}")[:16]
    return f"segtr:{digest}"


def _validate_day_trip_return_window(
    *,
    plan: StoredTripPlan,
    day_trip: StoredDayTripDestination | None,
    leg_timezone: str,
    trip: Trip | None = None,
    temporal: ResolvedTemporalFields | None = None,
    item: StoredScheduleItem | None = None,
    booking: StoredBooking | None = None,
    field_prefix: str = "body.payload",
    error_code: str = "DAY_TRIP_RETURN_WINDOW_EXCEEDED",
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> None:
    """Enforce a DayTrip's return_minute_of_day and any same-day outgoing transit cutoff."""
    cutoff_minute = day_trip_return_cutoff_minute(plan=plan, day_trip=day_trip)
    if day_trip is None or cutoff_minute is None:
        return

    start_utc: datetime | None = None
    end_utc: datetime | None = None
    local_time_obj: time | None = None
    duration_minutes: int = 0
    start_min_fallback: int = 0
    end_min_fallback: int = 0

    if temporal is not None:
        start_utc = temporal.start_utc
        end_utc = temporal.end_utc
        local_time_obj = temporal.local_time
        duration_minutes = temporal.duration_minutes
        start_min_fallback = temporal.start_minute
        end_min_fallback = temporal.end_minute
    elif item is not None:
        start_utc = item.start_utc
        end_utc = item.end_utc
        local_time_obj = item.local_time
        duration_minutes = item.duration_minutes
        start_min_fallback = item.start_minute
        end_min_fallback = item.end_minute
    elif booking is not None:
        start_utc = booking.start_utc
        end_utc = booking.end_utc
        local_time_obj = booking.local_time
        duration_minutes = booking.duration_minutes or 0
        if local_time_obj is not None:
            start_min_fallback = local_time_obj.hour * 60 + local_time_obj.minute
            end_min_fallback = start_min_fallback + duration_minutes
    else:
        return

    start_tz_name = (
        trip.start_timezone or (plan.legs[0].timezone if plan.legs else leg_timezone)
        if trip is not None
        else leg_timezone
    )
    ref_date = (
        trip.start_at_utc.astimezone(tz_provider.get_tzinfo(start_tz_name)).date()
        + timedelta(days=day_trip.scheduled_day - 1)
        if (
            trip is not None
            and trip.start_at_utc is not None
            and day_trip.scheduled_day is not None
        )
        else None
    )
    exceeded, unresolved, _, _, strictest = evaluate_day_trip_return_window(
        plan=plan,
        day_trip=day_trip,
        leg_timezone=leg_timezone,
        start_utc=start_utc,
        end_utc=end_utc,
        local_time_obj=local_time_obj,
        duration_minutes=duration_minutes,
        start_min_fallback=start_min_fallback,
        end_min_fallback=end_min_fallback,
        reference_date=ref_date,
        item_key=item.item_key if item is not None else "",
        tz_provider=tz_provider,
    )

    if unresolved:
        first_u = unresolved[0]
        unres_reasons = sorted(
            {
                "UNRESOLVED_DST_TIME",
                *(u.dst_status for u in unresolved),
                *([error_code] if error_code != "DAY_TRIP_RETURN_WINDOW_EXCEEDED" else []),
            }
        )
        req_decisions = sorted({u.source_item_id for u in unresolved})
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            detail=(
                f"Day-Trip cutoff '{first_u.source_item_id}' at {first_u.cutoff_hhmm} on "
                f"{first_u.reference_date.isoformat()} in {first_u.leg_timezone} requires an "
                f"explicit DST resolution ({first_u.dst_status})."
            ),
            validation_issues=(
                {
                    "field": f"{field_prefix}.local_time",
                    "code": first_u.dst_status.lower(),
                    "message": (
                        f"Day-Trip cutoff '{first_u.source_item_id}' ({first_u.cutoff_hhmm} in "
                        f"{first_u.leg_timezone}) has no confirmed DST resolution "
                        f"({first_u.dst_status})."
                    ),
                },
            ),
            extensions={
                "blocking_reasons": unres_reasons,
                "required_decisions": req_decisions,
            },
        )

    if exceeded:
        reasons = (
            [error_code, "DAY_TRIP_RETURN_WINDOW_EXCEEDED"]
            if error_code != "DAY_TRIP_RETURN_WINDOW_EXCEEDED"
            else ["DAY_TRIP_RETURN_WINDOW_EXCEEDED"]
        )
        eff_min = strictest.cutoff_minute if strictest is not None else cutoff_minute
        hh, mm = divmod(eff_min, 60)
        raise b2_val_err(
            f"{field_prefix}.local_time",
            "value_error",
            (
                f"Activity exceeds Day-Trip '{day_trip.day_trip_key}' return cutoff "
                f"{hh:02d}:{mm:02d} in {leg_timezone}."
            ),
            blocking_reasons=reasons,
        )


_CONFLICT_REVIEW_REASONS: frozenset[str] = frozenset(
    {
        "SCHEDULE_OVERLAP_OR_TRAVEL_GAP",
        "HARD_BOOKING_ENCROACHMENT",
        "PLACE_CLOSED",
        "DAY_BOUNDARY_OVERFLOW",
        "RIPPLE_KEEP_NEEDS_REVIEW",
        "TRANSPORT_SWITCH_KEEP_NEEDS_REVIEW",
    }
)

_CONFLICT_INPUT_PATCH_FIELDS: frozenset[str] = frozenset(
    {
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
    }
)


def _is_conflict_review_entry(nr: StoredNeedsReviewEntry, item_key: str) -> bool:
    """Return True iff `nr` is an OPEN Red-conflict review entry owned by `item_key`."""
    if (
        nr.source_kind != "SCHEDULE_ITEM"
        or nr.source_id != item_key
        or nr.resolution_status != "OPEN"
        or not nr.entry_key.startswith(f"item_review:{item_key}:")
    ):
        return False
    tokens = [tok.strip() for tok in nr.reason.split(",") if tok.strip()]
    return bool(tokens) and all(tok in _CONFLICT_REVIEW_REASONS for tok in tokens)


def _is_auto_clearable_conflict_needs_review(
    *,
    plan: StoredTripPlan,
    bookings: Sequence[StoredBooking],
    candidate_item: StoredScheduleItem,
) -> bool:
    """Fail-closed check that `candidate_item` is NEEDS_REVIEW solely from an item Red conflict.

    Parked/orphaned items (null or invalid scope), structural review entries (e.g. route change /
    refinalization), and items linked to a non-ACTIVE booking or open booking review entry MUST
    NEVER be auto-promoted to SCHEDULED by ordinary schedule.item.update.
    """
    if candidate_item.plan_status != "NEEDS_REVIEW":
        return False
    if candidate_item.leg_key is None or candidate_item.day_index is None:
        return False
    leg_by_key = {lg.leg_key: lg for lg in plan.legs}
    leg = leg_by_key.get(candidate_item.leg_key)
    if leg is None or not (leg.start_day <= candidate_item.day_index <= leg.end_day):
        return False
    if candidate_item.day_trip_key is not None:
        dt_by_key = {dt.day_trip_key: dt for dt in plan.day_trips}
        dt = dt_by_key.get(candidate_item.day_trip_key)
        if (
            dt is None
            or dt.base_leg_key != candidate_item.leg_key
            or dt.scheduled_day != candidate_item.day_index
        ):
            return False

    if candidate_item.booking_id is not None or candidate_item.booking_key is not None:
        active_bks = [bk for bk in bookings if bk.deleted_at is None]
        linked_bk = next(
            (
                bk
                for bk in active_bks
                if (
                    (candidate_item.booking_id is not None and bk.id == candidate_item.booking_id)
                    or (
                        candidate_item.booking_key is not None
                        and bk.booking_key == candidate_item.booking_key
                    )
                )
            ),
            None,
        )
        if linked_bk is None or linked_bk.status != "ACTIVE":
            return False
        bk_ids = {k for k in (candidate_item.booking_key, linked_bk.booking_key) if k is not None}
        if any(
            nr.resolution_status == "OPEN"
            and nr.source_kind in ("HARD_BOOKING", "BOOKING")
            and nr.source_id in bk_ids
            for nr in plan.needs_review
        ):
            return False

    open_item_entries = [
        nr
        for nr in plan.needs_review
        if (
            nr.source_kind == "SCHEDULE_ITEM"
            and nr.source_id == candidate_item.item_key
            and nr.resolution_status == "OPEN"
        )
    ]
    if not open_item_entries:
        return False
    return all(_is_conflict_review_entry(nr, candidate_item.item_key) for nr in open_item_entries)


async def _evaluate_ordinary_schedule_write_conflicts(
    *,
    domain_uow: SyncUnitOfWork,
    trip: Trip,
    plan: StoredTripPlan,
    existing_items: Sequence[StoredScheduleItem],
    candidate_item: StoredScheduleItem,
    allow_needs_review: bool,
    new_plan_revision: int,
    now: datetime,
    tz_provider: TzProvider,
    patch_keys: frozenset[str] | None = None,
) -> tuple[StoredScheduleItem, list[StoredNeedsReviewEntry] | None]:
    """Run live B1 conflict checks for ordinary schedule writes and enforce Red-conflict policy."""
    bookings = await domain_uow.itinerary.list_bookings_for_plan(plan_id=plan.id)
    can_auto_clear_conflict = _is_auto_clearable_conflict_needs_review(
        plan=plan,
        bookings=bookings,
        candidate_item=candidate_item,
    )
    if (
        candidate_item.plan_status == "NEEDS_REVIEW"
        and not can_auto_clear_conflict
        and patch_keys is not None
        and patch_keys.isdisjoint(_CONFLICT_INPUT_PATCH_FIELDS)
    ):
        # Metadata-only edits (e.g. title/notes) on structural or booking NEEDS_REVIEW items
        # preserve NEEDS_REVIEW and open structural/booking review entries untouched.
        return candidate_item, None

    places = await domain_uow.places.list_visible_places()
    wishlist = await domain_uow.places.list_wishlist_items_for_trip(trip_id=trip.id)

    try:
        pre_ctx = build_authoritative_execution_context(
            trip=trip,
            plan=plan,
            bookings=bookings,
            schedule_items=existing_items,
            places=places,
            wishlist_items=wishlist,
            tz_provider=tz_provider,
        )
        pre_eval = evaluate_schedule_conflicts(pre_ctx, tz_provider=tz_provider)
        pre_red_fps = {rf.finding_fingerprint for rf in pre_eval.red_errors}

        eval_candidate = (
            replace(candidate_item, plan_status="SCHEDULED")
            if (candidate_item.plan_status == "SCHEDULED" or can_auto_clear_conflict)
            else candidate_item
        )
        found_existing = False
        proposed_items: list[StoredScheduleItem] = []
        for it in existing_items:
            if it.id == candidate_item.id:
                proposed_items.append(eval_candidate)
                found_existing = True
            else:
                proposed_items.append(it)
        if not found_existing:
            proposed_items.append(eval_candidate)

        post_ctx = build_authoritative_execution_context(
            trip=trip,
            plan=plan,
            bookings=bookings,
            schedule_items=proposed_items,
            places=places,
            wishlist_items=wishlist,
            tz_provider=tz_provider,
        )
        post_eval = evaluate_schedule_conflicts(post_ctx, tz_provider=tz_provider)
    except ExecutionDomainError as exc:
        raise map_execution_domain_error(exc, field="body.payload") from exc

    relevant_red = [
        rf
        for rf in post_eval.red_errors
        if (
            candidate_item.item_key in rf.affected_item_ids
            or rf.finding_fingerprint not in pre_red_fps
        )
    ]

    if relevant_red:
        red_codes = sorted({rf.code for rf in relevant_red})
        if not allow_needs_review:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail=(
                    f"Schedule change introduces Red conflict(s): {', '.join(red_codes)}. "
                    "Resolve the conflict or explicitly confirm saving with "
                    "allow_needs_review=true."
                ),
                validation_issues=(
                    {
                        "field": "body.payload",
                        "code": "value_error",
                        "message": (
                            f"Schedule change introduces Red conflict(s): {', '.join(red_codes)}."
                        ),
                    },
                ),
                extensions={
                    "rule_set_version": EXECUTION_RULE_SET_VERSION,
                    "blocking_reasons": ["RED_CONFLICTS_REQUIRE_DECISION", *red_codes],
                    "required_decisions": [candidate_item.item_key],
                    "impact_preview": post_eval.to_canonical_dict(),
                },
            )
        final_item = replace(candidate_item, plan_status="NEEDS_REVIEW")
        reason_str = ",".join(red_codes)[:128]
        updated_nr = list(plan.needs_review)
        has_open_entry = False
        for idx, nr in enumerate(updated_nr):
            if _is_conflict_review_entry(nr, candidate_item.item_key):
                updated_nr[idx] = replace(
                    nr,
                    reason=reason_str,
                    original_target_id=candidate_item.leg_key or nr.original_target_id,
                )
                has_open_entry = True
                break
        if not has_open_entry:
            updated_nr.append(
                StoredNeedsReviewEntry(
                    id=uuid4(),
                    plan_id=plan.id,
                    entry_key=f"item_review:{candidate_item.item_key}:{new_plan_revision}",
                    source_kind="SCHEDULE_ITEM",
                    source_id=candidate_item.item_key,
                    reason=reason_str,
                    original_target_id=candidate_item.leg_key or "",
                    resolution_status="OPEN",
                    resolved_at=None,
                )
            )
        return final_item, updated_nr

    post_ctx_item_ids = {it.item_id for it in post_ctx.items}
    if can_auto_clear_conflict and candidate_item.item_key in post_ctx_item_ids:
        cleared_item = replace(candidate_item, plan_status="SCHEDULED")
        resolved_nr = [
            (
                replace(nr, resolution_status="RESOLVED", resolved_at=now)
                if _is_conflict_review_entry(nr, candidate_item.item_key)
                else nr
            )
            for nr in plan.needs_review
        ]
        nr_changed = any(a != b for a, b in zip(plan.needs_review, resolved_nr, strict=True))
        return cleared_item, (resolved_nr if nr_changed else None)

    return candidate_item, None


async def _resolve_place_reference(
    domain_uow: SyncUnitOfWork,
    *,
    raw_place_ref: str | None,
    field: str,
) -> tuple[UUID | None, str | None]:
    if raw_place_ref is None:
        return None, None
    try:
        cand_uuid = UUID(raw_place_ref)
    except ValueError:
        return None, raw_place_ref
    place = await domain_uow.places.get_place_by_id(place_id=cand_uuid)
    if place is None or place.deleted_at is not None:
        raise b2_val_err(
            field,
            "value_error",
            "Referenced place was not found or is not accessible.",
            blocking_reasons=["CROSS_SCOPE_REFERENCE"],
        )
    return place.id, None


def _validate_leg_day_and_day_trip(
    *,
    plan: StoredTripPlan,
    leg_key: str,
    day_index: int,
    day_trip_key: str | None,
    field_prefix: str = "body.payload",
    error_code: str = "CROSS_SCOPE_REFERENCE",
) -> tuple[str, StoredDayTripDestination | None]:
    """Validate leg/day/day-trip invariants and return `(leg_timezone, day_trip_or_none)`."""
    leg_map = {lg.leg_key: lg for lg in plan.legs}
    leg = leg_map.get(leg_key)
    if leg is None:
        raise b2_val_err(
            f"{field_prefix}.leg_key",
            "value_error",
            f"Unknown leg_key '{leg_key}' in TripPlan.",
            blocking_reasons=[error_code],
        )
    if not (leg.start_day <= day_index <= leg.end_day):
        raise b2_val_err(
            f"{field_prefix}.day_index",
            "value_error",
            (
                f"day_index={day_index} is outside leg '{leg_key}' "
                f"range {leg.start_day}..{leg.end_day}."
            ),
            blocking_reasons=[error_code],
        )
    day_trip = validate_day_trip_scope_for_plan(
        plan=plan,
        leg_key=leg_key,
        day_index=day_index,
        day_trip_key=day_trip_key,
        field_prefix=field_prefix,
        error_code=error_code,
    )
    return leg.timezone, day_trip


def _validate_booking_target(
    *,
    plan: StoredTripPlan,
    target_kind: BookingTargetKind,
    target_id: str,
    scheduled_day: int | None,
    field_prefix: str = "body.payload",
    error_code: str = "CROSS_SCOPE_REFERENCE",
) -> tuple[str | None, str | None, str, StoredDayTripDestination | None]:
    """Validate booking target against TripPlan; return `(leg_key, dt_key, tz, day_trip)`."""
    leg_map = {lg.leg_key: lg for lg in plan.legs}
    dt_map = {dt.day_trip_key: dt for dt in plan.day_trips}
    tr_map = {tr.transit_key: tr for tr in plan.inter_leg_transits}
    bt_map = {bt.boundary_key: bt for bt in plan.boundary_transits}
    default_tz = plan.legs[0].timezone if plan.legs else "UTC"

    if target_kind == "LEG":
        leg = leg_map.get(target_id)
        if leg is None:
            raise b2_val_err(
                f"{field_prefix}.target_id",
                "value_error",
                f"Target leg '{target_id}' does not exist in TripPlan.",
                blocking_reasons=[error_code],
            )
        if scheduled_day is not None and not (leg.start_day <= scheduled_day <= leg.end_day):
            raise b2_val_err(
                f"{field_prefix}.scheduled_day",
                "value_error",
                (
                    f"scheduled_day={scheduled_day} outside leg '{target_id}' "
                    f"({leg.start_day}..{leg.end_day})."
                ),
                blocking_reasons=[error_code],
            )
        return leg.leg_key, None, leg.timezone, None

    if target_kind == "DAY_TRIP":
        dt = dt_map.get(target_id)
        if dt is None or dt.base_leg_key not in leg_map:
            raise b2_val_err(
                f"{field_prefix}.target_id",
                "value_error",
                f"Target day_trip '{target_id}' does not exist in TripPlan.",
                blocking_reasons=[error_code],
            )
        base_leg = leg_map[dt.base_leg_key]
        if dt.scheduled_day is None:
            reasons = (
                [error_code, "DAY_TRIP_UNSCHEDULED"]
                if error_code != "DAY_TRIP_UNSCHEDULED"
                else ["DAY_TRIP_UNSCHEDULED"]
            )
            raise b2_val_err(
                f"{field_prefix}.target_id",
                "value_error",
                f"Target day_trip '{target_id}' has no scheduled_day assigned in TripPlan.",
                blocking_reasons=reasons,
            )
        if scheduled_day is not None and scheduled_day != dt.scheduled_day:
            reasons = (
                [error_code, "DAY_TRIP_DAY_MISMATCH"]
                if error_code != "DAY_TRIP_DAY_MISMATCH"
                else ["DAY_TRIP_DAY_MISMATCH"]
            )
            raise b2_val_err(
                f"{field_prefix}.scheduled_day",
                "value_error",
                (
                    f"scheduled_day={scheduled_day} does not match day_trip '{target_id}' "
                    f"scheduled_day={dt.scheduled_day}."
                ),
                blocking_reasons=reasons,
            )
        return base_leg.leg_key, dt.day_trip_key, base_leg.timezone, dt

    if target_kind == "TRANSIT":
        tr = tr_map.get(target_id)
        if tr is None:
            raise b2_val_err(
                f"{field_prefix}.target_id",
                "value_error",
                f"Target transit '{target_id}' does not exist in TripPlan.",
                blocking_reasons=[error_code],
            )
        from_leg = leg_map.get(tr.from_leg_key)
        if scheduled_day is not None and not (1 <= scheduled_day <= plan.total_days):
            raise b2_val_err(
                f"{field_prefix}.scheduled_day",
                "value_error",
                f"scheduled_day={scheduled_day} outside plan days 1..{plan.total_days}.",
                blocking_reasons=[error_code],
            )
        return (
            from_leg.leg_key if from_leg is not None else None,
            None,
            from_leg.timezone if from_leg is not None else default_tz,
            None,
        )

    # BOUNDARY_TRANSIT
    bt = bt_map.get(target_id)
    if bt is None:
        raise b2_val_err(
            f"{field_prefix}.target_id",
            "value_error",
            f"Target boundary_transit '{target_id}' does not exist in TripPlan.",
            blocking_reasons=[error_code],
        )
    if scheduled_day is not None and not (1 <= scheduled_day <= plan.total_days):
        raise b2_val_err(
            f"{field_prefix}.scheduled_day",
            "value_error",
            f"scheduled_day={scheduled_day} outside plan days 1..{plan.total_days}.",
            blocking_reasons=[error_code],
        )
    first_leg = sorted(plan.legs, key=lambda x: x.position)[0] if plan.legs else None
    last_leg = sorted(plan.legs, key=lambda x: x.position)[-1] if plan.legs else None
    chosen = first_leg if bt.boundary_kind == "START" else last_leg
    return (
        chosen.leg_key if chosen is not None else None,
        None,
        chosen.timezone if chosen is not None else default_tz,
        None,
    )


async def _enqueue_booking_outbox_intents(
    domain_uow: SyncUnitOfWork,
    *,
    account_id: UUID,
    booking: StoredBooking,
    now: datetime,
) -> None:
    """Supersede pending booking outbox rows and enqueue generation-aware future reminders."""
    await domain_uow.cancel_pending_outbox(
        aggregate_type="booking",
        aggregate_id=str(booking.id),
    )
    if booking.status == "CANCELLED":
        dedup_key = build_notification_dedup_key(
            channel="local_hook",
            recipient_account_id=str(account_id),
            source_entity_type="booking",
            source_entity_id=str(booking.id),
            milestone_kind="cancelled",
            occurrence_utc=now,
            schedule_generation=booking.version,
        )
        await domain_uow.enqueue_outbox(
            OutboxMessageInput(
                aggregate_type="booking",
                aggregate_id=str(booking.id),
                event_type="reminder.booking.cancelled",
                dedup_key=dedup_key,
                payload={
                    "booking_id": str(booking.id),
                    "trip_id": str(booking.trip_id),
                    "milestone_kind": "cancelled",
                    "occurrence_utc": format_utc_iso(now),
                    "schedule_generation": booking.version,
                },
                available_at=now,
            )
        )
        return

    if booking.status != "ACTIVE":
        return

    milestones: list[tuple[str, datetime]] = []
    if booking.free_cancellation_deadline_utc is not None:
        milestones.append(("free_cancel_deadline", booking.free_cancellation_deadline_utc))
    if booking.start_utc is not None:
        milestones.append(("booking_start", booking.start_utc))

    for kind, milestone_dt in milestones:
        if not is_future_milestone(milestone_dt, now=now):
            continue
        dedup_key = build_notification_dedup_key(
            channel="local_hook",
            recipient_account_id=str(account_id),
            source_entity_type="booking",
            source_entity_id=str(booking.id),
            milestone_kind=kind,
            occurrence_utc=milestone_dt,
            schedule_generation=booking.version,
        )
        await domain_uow.enqueue_outbox(
            OutboxMessageInput(
                aggregate_type="booking",
                aggregate_id=str(booking.id),
                event_type="reminder.booking.changed",
                dedup_key=dedup_key,
                payload={
                    "booking_id": str(booking.id),
                    "trip_id": str(booking.trip_id),
                    "milestone_kind": kind,
                    "occurrence_utc": format_utc_iso(milestone_dt),
                    "schedule_generation": booking.version,
                },
                available_at=now,
            )
        )


async def _enqueue_checklist_outbox_intents(
    domain_uow: SyncUnitOfWork,
    *,
    account_id: UUID,
    item: StoredChecklistItem,
    now: datetime,
    cancel_existing: bool,
) -> None:
    """Supersede pending checklist outbox rows and enqueue generation-aware reminder intents."""
    if cancel_existing:
        await domain_uow.cancel_pending_outbox(
            aggregate_type="checklist_item",
            aggregate_id=str(item.id),
        )
    if item.deleted_at is not None or item.status in {"DONE", "SKIPPED"}:
        dedup_key = build_notification_dedup_key(
            channel="local_hook",
            recipient_account_id=str(account_id),
            source_entity_type="checklist_item",
            source_entity_id=str(item.id),
            milestone_kind="cancelled",
            occurrence_utc=now,
            schedule_generation=item.version,
        )
        await domain_uow.enqueue_outbox(
            OutboxMessageInput(
                aggregate_type="checklist_item",
                aggregate_id=str(item.id),
                event_type="reminder.checklist.cancelled",
                dedup_key=dedup_key,
                payload={
                    "checklist_item_id": str(item.id),
                    "trip_id": str(item.trip_id),
                    "milestone_kind": "cancelled",
                    "occurrence_utc": format_utc_iso(now),
                    "schedule_generation": item.version,
                },
                available_at=now,
            )
        )
        return

    if item.due_date is not None:
        milestone_dt = checklist_due_milestone_utc(item.due_date)
        if is_future_milestone(milestone_dt, now=now):
            dedup_key = build_notification_dedup_key(
                channel="local_hook",
                recipient_account_id=str(account_id),
                source_entity_type="checklist_item",
                source_entity_id=str(item.id),
                milestone_kind="due_date",
                occurrence_utc=milestone_dt,
                schedule_generation=item.version,
            )
            await domain_uow.enqueue_outbox(
                OutboxMessageInput(
                    aggregate_type="checklist_item",
                    aggregate_id=str(item.id),
                    event_type="reminder.checklist.scheduled",
                    dedup_key=dedup_key,
                    payload={
                        "checklist_item_id": str(item.id),
                        "trip_id": str(item.trip_id),
                        "milestone_kind": "due_date",
                        "occurrence_utc": format_utc_iso(milestone_dt),
                        "schedule_generation": item.version,
                    },
                    available_at=now,
                )
            )


async def _resolve_fx_snapshot_for_booking(
    domain_uow: SyncUnitOfWork,
    *,
    trip: Trip,
    account_id: UUID,
    source_currency: str,
    fx_snapshot_id_str: str | None,
    inline_fx: dict[str, Any] | None,
    now: datetime,
) -> StoredFxRateSnapshot:
    """Resolve or create an immutable StoredFxRateSnapshot for booking monetary commitment."""
    if fx_snapshot_id_str is not None:
        snap = await domain_uow.finance.get_fx_snapshot_by_id(snapshot_id=UUID(fx_snapshot_id_str))
        if snap is None or snap.trip_id != trip.id:
            raise b2_val_err(
                "body.payload.fx_snapshot_id",
                "value_error",
                "FX snapshot was not found for this trip.",
                blocking_reasons=["FX_SNAPSHOT_NOT_FOUND"],
            )
        if snap.base_currency != source_currency or snap.quote_currency != trip.base_currency:
            raise b2_val_err(
                "body.payload.fx_snapshot_id",
                "value_error",
                f"FX snapshot {snap.base_currency}->{snap.quote_currency} does not match "
                f"{source_currency}->{trip.base_currency}.",
                blocking_reasons=["CURRENCY_MISMATCH"],
            )
        return snap

    if inline_fx is not None:
        if (
            inline_fx["base_currency"] != source_currency
            or inline_fx["quote_currency"] != trip.base_currency
        ):
            raise b2_val_err(
                "body.payload.fx_snapshot",
                "value_error",
                f"FX snapshot {inline_fx['base_currency']}->{inline_fx['quote_currency']} does not "
                f"match {source_currency}->{trip.base_currency}.",
                blocking_reasons=["CURRENCY_MISMATCH"],
            )
        existing_fx = await domain_uow.finance.get_fx_snapshot_by_key(
            trip_id=trip.id,
            snapshot_key=inline_fx["snapshot_key"],
        )
        if existing_fx is not None:
            return existing_fx
        obs_dt, _ = parse_utc_instant_strict(
            inline_fx["observed_at_utc"], "body.payload.fx_snapshot.observed_at_utc"
        )
        try:
            domain_fx = FxRateSnapshot(
                snapshot_id=inline_fx["snapshot_key"],
                base_currency=inline_fx["base_currency"],
                quote_currency=inline_fx["quote_currency"],
                rate=inline_fx["rate"],
                source_type=inline_fx["source_type"],
                source_ref=inline_fx["source_ref"],
                observed_at_utc=inline_fx["observed_at_utc"],
                rounding_mode=inline_fx["rounding_mode"],
                currency_registry_version=inline_fx["currency_registry_version"],
            )
        except MoneyDomainError as exc:
            raise b2_val_err(
                "body.payload.fx_snapshot",
                "value_error",
                exc.message,
                blocking_reasons=[exc.code],
            ) from exc
        new_snap = StoredFxRateSnapshot(
            id=uuid4(),
            snapshot_key=domain_fx.snapshot_id,
            trip_id=trip.id,
            scope_id=trip.scope_id,
            owner_account_id=account_id,
            base_currency=domain_fx.base_currency,
            quote_currency=domain_fx.quote_currency,
            currency_registry_version=domain_fx.currency_registry_version,
            rate=domain_fx.canonical_rate_str,
            source_type=domain_fx.source_type,
            source_ref=domain_fx.source_ref,
            rounding_mode=domain_fx.rounding_mode,
            observed_at_utc=obs_dt,
            created_at=now,
        )
        return await domain_uow.finance.create_fx_snapshot(new_snap)

    if source_currency == trip.base_currency:
        ident_key = f"identity:{source_currency}:{trip.base_currency}"
        existing_ident = await domain_uow.finance.get_fx_snapshot_by_key(
            trip_id=trip.id,
            snapshot_key=ident_key,
        )
        if existing_ident is not None:
            return existing_ident
        ident_snap = StoredFxRateSnapshot(
            id=uuid4(),
            snapshot_key=ident_key,
            trip_id=trip.id,
            scope_id=trip.scope_id,
            owner_account_id=account_id,
            base_currency=source_currency,
            quote_currency=trip.base_currency,
            currency_registry_version=CURRENCY_REGISTRY_VERSION,
            rate="1",
            source_type="MANUAL_OVERRIDE",
            source_ref="same_currency_identity",
            rounding_mode="ROUND_HALF_EVEN",
            observed_at_utc=now,
            created_at=now,
        )
        return await domain_uow.finance.create_fx_snapshot(ident_snap)

    raise b2_val_err(
        "body.payload.fx_snapshot",
        "missing",
        f"FX snapshot required to convert {source_currency} -> {trip.base_currency}.",
        blocking_reasons=["CURRENCY_MISMATCH"],
    )


async def _cancel_booking_budget_commitment_if_present(
    domain_uow: SyncUnitOfWork,
    *,
    trip: Trip,
    plan: StoredTripPlan,
    booking: StoredBooking,
    expected_versions: Mapping[str, int],
    operation_id: str,
    now: datetime,
    affected: list[AffectedEntityAck],
) -> StoredTripBudgetState | None:
    """Transition an active BudgetBookingCommitment to CANCELLED and restore estimate fallback."""
    budget = await domain_uow.finance.get_budget_state_by_trip_id_for_update(trip_id=trip.id)
    if budget is None:
        return None
    exp_bv = expected_versions.get("budget_version")
    if exp_bv is not None and exp_bv != budget.version:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="TripBudgetState version conflict; refresh and retry.",
            extensions={
                "conflict_entity_type": "trip_budget",
                "conflict_entity_id": str(budget.id),
                "server_version": budget.version,
                "server_bundle": _build_b2_server_bundle(trip=trip, plan=plan, budget=budget),
            },
        )
    existing_commit: StoredBudgetBookingCommitment | None = None
    for c in budget.booking_commitments:
        if c.booking_id == booking.id or c.booking_key == booking.booking_key:
            existing_commit = c
            break
    if existing_commit is None or existing_commit.status == "CANCELLED":
        return budget

    cancelled_domain_commit = replace(existing_commit.to_domain(), status="CANCELLED")
    try:
        updated_domain_budget = upsert_booking_commitment(
            budget.to_domain(),
            booking=cancelled_domain_commit,
            recorded_at_utc=format_utc_iso(now),
        )
    except MoneyDomainError as exc:
        raise b2_val_err(
            "body.entity_id", "value_error", exc.message, blocking_reasons=[exc.code]
        ) from exc

    cancelled_stored_commit = replace(
        existing_commit,
        status="CANCELLED",
        updated_at=now,
    )
    await domain_uow.finance.upsert_booking_commitment(cancelled_stored_commit)
    latest_rev = updated_domain_budget.forecast_history[-1]
    stored_rev = StoredForecastRevisionSnapshot(
        id=uuid4(),
        budget_state_id=budget.id,
        trip_id=trip.id,
        scope_id=trip.scope_id,
        owner_account_id=budget.owner_account_id,
        revision=latest_rev.revision,
        recorded_at_utc=now,
        reason=latest_rev.reason,
        forecast_total_minor=latest_rev.forecast_total_minor,
        unbooked_estimates_minor=latest_rev.unbooked_estimates_minor,
        confirmed_bookings_minor=latest_rev.confirmed_bookings_minor,
        created_at=now,
    )
    await domain_uow.finance.append_forecast_revision(stored_rev)
    updated_budget = replace(
        budget,
        forecast_revision=updated_domain_budget.forecast_revision,
        version=budget.version + 1,
        updated_at=now,
        forecast_history=(*budget.forecast_history, stored_rev),
        booking_commitments=tuple(
            cancelled_stored_commit if c.id == existing_commit.id else c
            for c in budget.booking_commitments
        ),
    )
    persisted_budget = await domain_uow.finance.update_budget_state(updated_budget)
    affected.append(
        await _emit_change(
            domain_uow,
            scope_id=trip.scope_id,
            entity_type="trip_budget",
            entity_id=persisted_budget.id,
            change_type=SyncChangeType.UPSERT,
            entity_version=persisted_budget.version,
            operation_id=operation_id,
            payload_dto=persisted_budget.to_sync_dto(),
            deleted_at=None,
            now=now,
        )
    )
    return persisted_budget


async def _prepare_and_persist_transport_switch_budget_impact(
    domain_uow: SyncUnitOfWork,
    *,
    trip: Trip,
    plan: StoredTripPlan,
    budget: StoredTripBudgetState,
    account_id: UUID,
    transport_req: TransportSwitchRequest,
    fresh_preview: TransportSwitchPreview,
    from_item: StoredScheduleItem | None,
    to_item: StoredScheduleItem | None,
    bookings_by_key: Mapping[str, StoredBooking],
    is_booked_detach: bool,
    operation_id: str,
    now: datetime,
    affected: list[AffectedEntityAck],
) -> StoredTripBudgetState | None:
    """Persist accepted transport-switch BUDGET_COST_IMPACT atomically without corrupting baseline.

    Preserves InitialTargetBaseline immutability, BudgetBookingCommitment anti-double-counting,
    and ActualSpending separation. Never fabricates 0 for unknown prices, never auto-cancels an
    external booking commitment on detach, and never blindly subtracts from unrelated estimates.
    """
    if fresh_preview.new_cost_trip_minor_str is None:
        return None
    new_cost_minor = int(fresh_preview.new_cost_trip_minor_str)
    planned_cost_minor = (
        int(fresh_preview.planned_cost_trip_minor_str)
        if fresh_preview.planned_cost_trip_minor_str is not None
        else None
    )
    delta_str = fresh_preview.cost_delta_vs_planned_minor_str
    seg_key = _segment_transport_estimate_key(transport_req.from_item_id, transport_req.to_item_id)

    matched_transit = None
    if (
        from_item is not None
        and to_item is not None
        and from_item.leg_key is not None
        and to_item.leg_key is not None
        and from_item.leg_key != to_item.leg_key
    ):
        matched_transit = next(
            (
                tr
                for tr in plan.inter_leg_transits
                if tr.from_leg_key == from_item.leg_key and tr.to_leg_key == to_item.leg_key
            ),
            None,
        )
    if matched_transit is None and transport_req.inter_leg_booking_id is not None:
        target_bk = bookings_by_key.get(transport_req.inter_leg_booking_id)
        if target_bk is not None and target_bk.target_kind == "TRANSIT":
            matched_transit = next(
                (tr for tr in plan.inter_leg_transits if tr.transit_key == target_bk.target_id),
                None,
            )

    leg_by_key = {lg.leg_key: lg for lg in plan.legs}
    target_leg_key = (
        (to_item.leg_key if to_item is not None else None)
        or (from_item.leg_key if from_item is not None else None)
        or (plan.legs[0].leg_key if plan.legs else "trip")
    )
    target_dt_key = to_item.day_trip_key if to_item is not None else None
    target_country = (
        leg_by_key[target_leg_key].country_code if target_leg_key in leg_by_key else None
    )

    confirmed_replaced_keys = {
        c.linked_estimate_key
        for c in budget.booking_commitments
        if c.status == "CONFIRMED" and c.linked_estimate_key is not None
    }
    identity_fx = await _resolve_fx_snapshot_for_booking(
        domain_uow,
        trip=trip,
        account_id=account_id,
        source_currency=trip.base_currency,
        fx_snapshot_id_str=None,
        inline_fx=None,
        now=now,
    )

    def _build_estimate(
        existing_row: StoredBudgetEstimateItem | None,
        *,
        estimate_key: str,
        level: CostLevel,
        source_ref_id: str,
        category: CostCategory,
        amount_minor: int,
        note: str,
    ) -> StoredBudgetEstimateItem:
        return StoredBudgetEstimateItem(
            id=existing_row.id if existing_row is not None else uuid4(),
            budget_state_id=budget.id,
            trip_id=trip.id,
            scope_id=trip.scope_id,
            owner_account_id=account_id,
            estimate_key=estimate_key,
            level=level,
            source_ref_id=source_ref_id,
            category=category,
            unit_basis="GROUP_FLAT",
            unit_amount_minor=amount_minor,
            days_applied=1,
            nights_applied=0,
            room_capacity=existing_row.room_capacity if existing_row is not None else 2,
            vehicle_capacity=existing_row.vehicle_capacity if existing_row is not None else 4,
            trips_count=1,
            source_amount_minor=amount_minor,
            source_currency=trip.base_currency,
            converted_trip_minor=amount_minor,
            trip_currency=trip.base_currency,
            currency_registry_version=identity_fx.currency_registry_version,
            fx_snapshot_id=identity_fx.id,
            fx_snapshot=identity_fx,
            included_in_main_ticket=False,
            country_code=existing_row.country_code if existing_row is not None else target_country,
            is_reentry_surcharge=False,
            is_active=True,
            notes=note[:1000],
            created_at=existing_row.created_at if existing_row is not None else now,
            updated_at=now,
        )

    seg_level: CostLevel = (
        "INTERNAL_TRANSIT"
        if matched_transit is not None
        else ("DESTINATION_DAY_TRIP" if target_dt_key is not None else "DESTINATION_MAIN_STOP")
    )
    seg_source_ref = (
        matched_transit.transit_key
        if matched_transit is not None
        else (target_dt_key or target_leg_key)
    )
    seg_category: CostCategory = (
        "INTER_LEG_TRANSIT" if matched_transit is not None else "LOCAL_TRANSIT"
    )
    switch_note = (
        f"transport_switch:{transport_req.planned_mode}->{transport_req.new_mode}"
        f";new_minor={new_cost_minor}"
        + (f";delta_minor={delta_str}" if delta_str is not None else "")
    )

    existing_seg = next(
        (
            e
            for e in budget.estimates
            if e.is_active
            and e.estimate_key == seg_key
            and e.estimate_key not in confirmed_replaced_keys
        ),
        None,
    )

    estimates_to_upsert: list[StoredBudgetEstimateItem] = []
    if is_booked_detach:
        # Keep existing confirmed booking commitment intact; add replacement mode estimate.
        estimates_to_upsert.append(
            _build_estimate(
                existing_seg,
                estimate_key=seg_key,
                level=seg_level,
                source_ref_id=seg_source_ref,
                category=seg_category,
                amount_minor=new_cost_minor,
                note=switch_note,
            )
        )
    elif existing_seg is not None:
        # Direct replacement of an existing segment transport estimate.
        estimates_to_upsert.append(
            _build_estimate(
                existing_seg,
                estimate_key=seg_key,
                level=existing_seg.level,
                source_ref_id=existing_seg.source_ref_id,
                category=existing_seg.category,
                amount_minor=new_cost_minor,
                note=switch_note,
            )
        )
    elif matched_transit is not None:
        if matched_transit.included_in_main_ticket:
            estimates_to_upsert.append(
                _build_estimate(
                    None,
                    estimate_key=seg_key,
                    level="INTERNAL_TRANSIT",
                    source_ref_id=matched_transit.transit_key,
                    category="INTER_LEG_TRANSIT",
                    amount_minor=new_cost_minor,
                    note=switch_note,
                )
            )
        else:
            existing_tr_est = next(
                (
                    e
                    for e in budget.estimates
                    if e.is_active
                    and not e.included_in_main_ticket
                    and e.level == "INTERNAL_TRANSIT"
                    and e.source_ref_id == matched_transit.transit_key
                    and e.estimate_key not in confirmed_replaced_keys
                ),
                None,
            )
            if existing_tr_est is not None:
                estimates_to_upsert.append(
                    _build_estimate(
                        existing_tr_est,
                        estimate_key=existing_tr_est.estimate_key,
                        level=existing_tr_est.level,
                        source_ref_id=existing_tr_est.source_ref_id,
                        category=existing_tr_est.category,
                        amount_minor=new_cost_minor,
                        note=switch_note,
                    )
                )
            else:
                estimates_to_upsert.append(
                    _build_estimate(
                        None,
                        estimate_key=seg_key,
                        level="INTERNAL_TRANSIT",
                        source_ref_id=matched_transit.transit_key,
                        category="INTER_LEG_TRANSIT",
                        amount_minor=new_cost_minor,
                        note=switch_note,
                    )
                )
    else:
        # Intra-leg switch: if a matching unbooked LOCAL_TRANSIT bucket exists, carve out the
        # planned cost once into a dedicated segment line so forecast reflects the exact delta
        # without ever touching unrelated LODGING or SIGHTSEEING estimates.
        existing_local_est: StoredBudgetEstimateItem | None = None
        if target_dt_key is not None:
            existing_local_est = next(
                (
                    e
                    for e in budget.estimates
                    if e.is_active
                    and not e.included_in_main_ticket
                    and e.category == "LOCAL_TRANSIT"
                    and e.level == "DESTINATION_DAY_TRIP"
                    and e.source_ref_id == target_dt_key
                    and e.estimate_key not in confirmed_replaced_keys
                    and not e.estimate_key.startswith("segtr:")
                ),
                None,
            )
        if existing_local_est is None:
            existing_local_est = next(
                (
                    e
                    for e in budget.estimates
                    if e.is_active
                    and not e.included_in_main_ticket
                    and e.category == "LOCAL_TRANSIT"
                    and e.level == "DESTINATION_MAIN_STOP"
                    and e.source_ref_id == target_leg_key
                    and e.estimate_key not in confirmed_replaced_keys
                    and not e.estimate_key.startswith("segtr:")
                ),
                None,
            )
        if (
            existing_local_est is not None
            and planned_cost_minor is not None
            and planned_cost_minor > 0
            and existing_local_est.converted_trip_minor > 0
        ):
            carve = min(existing_local_est.converted_trip_minor, planned_cost_minor)
            remaining_local = existing_local_est.converted_trip_minor - carve
            estimates_to_upsert.append(
                _build_estimate(
                    existing_local_est,
                    estimate_key=existing_local_est.estimate_key,
                    level=existing_local_est.level,
                    source_ref_id=existing_local_est.source_ref_id,
                    category=existing_local_est.category,
                    amount_minor=remaining_local,
                    note=existing_local_est.notes,
                )
            )
        estimates_to_upsert.append(
            _build_estimate(
                None,
                estimate_key=seg_key,
                level=seg_level,
                source_ref_id=seg_source_ref,
                category="LOCAL_TRANSIT",
                amount_minor=new_cost_minor,
                note=switch_note,
            )
        )

    upsert_by_key = {e.estimate_key: e for e in estimates_to_upsert}
    merged_estimates: list[StoredBudgetEstimateItem] = [
        upsert_by_key.get(e.estimate_key, e) for e in budget.estimates
    ]
    existing_keys = {e.estimate_key for e in budget.estimates}
    for est in estimates_to_upsert:
        if est.estimate_key not in existing_keys:
            merged_estimates.append(est)

    rev_reason = f"TRANSPORT_SWITCH:{transport_req.planned_mode}->{transport_req.new_mode}"
    try:
        updated_domain_budget = update_forecast_estimates(
            budget.to_domain(),
            estimates=[e.to_domain() for e in merged_estimates],
            updated_at_utc=format_utc_iso(now),
            reason=rev_reason,
        )
    except MoneyDomainError as exc:
        raise b2_val_err(
            "body.payload.request",
            "value_error",
            exc.message,
            blocking_reasons=[exc.code],
        ) from exc

    persisted_upserts: dict[str, StoredBudgetEstimateItem] = {}
    for est in estimates_to_upsert:
        saved_est = await domain_uow.finance.upsert_budget_estimate(est)
        persisted_upserts[saved_est.estimate_key] = saved_est

    final_estimates = tuple(persisted_upserts.get(e.estimate_key, e) for e in merged_estimates)
    latest_rev = updated_domain_budget.forecast_history[-1]
    stored_rev = StoredForecastRevisionSnapshot(
        id=uuid4(),
        budget_state_id=budget.id,
        trip_id=trip.id,
        scope_id=trip.scope_id,
        owner_account_id=account_id,
        revision=latest_rev.revision,
        recorded_at_utc=now,
        reason=latest_rev.reason,
        forecast_total_minor=latest_rev.forecast_total_minor,
        unbooked_estimates_minor=latest_rev.unbooked_estimates_minor,
        confirmed_bookings_minor=latest_rev.confirmed_bookings_minor,
        created_at=now,
    )
    await domain_uow.finance.append_forecast_revision(stored_rev)
    updated_budget = replace(
        budget,
        forecast_revision=updated_domain_budget.forecast_revision,
        version=budget.version + 1,
        updated_at=now,
        estimates=final_estimates,
        forecast_history=(*budget.forecast_history, stored_rev),
    )
    persisted_budget = await domain_uow.finance.update_budget_state(updated_budget)
    affected.append(
        await _emit_change(
            domain_uow,
            scope_id=trip.scope_id,
            entity_type="trip_budget",
            entity_id=persisted_budget.id,
            change_type=SyncChangeType.UPSERT,
            entity_version=persisted_budget.version,
            operation_id=operation_id,
            payload_dto=persisted_budget.to_sync_dto(),
            deleted_at=None,
            now=now,
        )
    )
    return persisted_budget


def _verify_preview_token_if_present(
    signer: PreviewTokenSigner,
    *,
    raw_token: str | None,
    expected_kind: PreviewTokenKind,
    account_id: str,
    trip_id: UUID,
    plan_id: UUID,
    current_plan_revision: int,
    expected_rule_set_version: str,
    expected_hash: str,
    now: datetime,
) -> str | None:
    if raw_token is None:
        return None
    claims = signer.verify(raw_token)
    if claims is None:
        return "PREVIEW_TOKEN_INVALID"
    if (
        claims.kind != expected_kind
        or claims.account_id != account_id
        or claims.trip_id != str(trip_id)
        or claims.entity_id != str(plan_id)
    ):
        return "PREVIEW_TOKEN_SCOPE_MISMATCH"
    if claims.expires_at_utc <= now:
        return "PREVIEW_TOKEN_EXPIRED"
    if claims.rule_set_version != expected_rule_set_version:
        return "RULE_SET_VERSION_MISMATCH"
    if claims.base_revision != current_plan_revision:
        return "STALE_PREVIEW_REVISION"
    if claims.preview_input_hash != expected_hash:
        return "PREVIEW_HASH_MISMATCH"
    return None


async def resolve_b2_command_trip_id(
    pre_uow: SyncUnitOfWork,
    *,
    command_type: SyncCommandType,
    entity_id: UUID,
    canonical: Mapping[str, Any],
) -> UUID:
    """Resolve owning Trip UUID for pre-auth scope membership verification."""
    if command_type in {
        SyncCommandType.SCHEDULE_ITEM_CREATE,
        SyncCommandType.BOOKING_UPSERT,
        SyncCommandType.LODGING_UPSERT,
        SyncCommandType.CHECKLIST_ITEM_CREATE,
    }:
        return UUID(str(canonical["trip_id"]))

    if command_type in {
        SyncCommandType.SCHEDULE_ITEM_UPDATE,
        SyncCommandType.SCHEDULE_ITEM_DELETE,
        SyncCommandType.SCHEDULE_ITEM_SET_STATUS,
        SyncCommandType.SCHEDULE_ITEM_PIN_TOGGLE,
    }:
        item = await pre_uow.itinerary.get_schedule_item_by_id(item_id=entity_id)
        if item is None:
            raise AppError(code=ErrorCode.NOT_FOUND, detail="Schedule item was not found.")
        return item.trip_id

    if command_type in {
        SyncCommandType.SCHEDULE_RIPPLE_SHIFT_APPLY,
        SyncCommandType.SCHEDULE_DISRUPTION_APPLY,
        SyncCommandType.SCHEDULE_TRANSPORT_SWITCH,
        SyncCommandType.NEEDS_REVIEW_RESOLVE,
    }:
        plan = await pre_uow.itinerary.get_plan_by_id(plan_id=entity_id)
        if plan is None:
            raise AppError(code=ErrorCode.NOT_FOUND, detail="TripPlan was not found.")
        return plan.trip_id

    if command_type == SyncCommandType.BOOKING_CANCEL:
        booking = await pre_uow.itinerary.get_booking_by_id(booking_id=entity_id)
        if booking is None:
            raise AppError(code=ErrorCode.NOT_FOUND, detail="Booking was not found.")
        return booking.trip_id

    if command_type == SyncCommandType.LODGING_DELETE:
        lodging = await pre_uow.itinerary.get_lodging_by_id(lodging_id=entity_id)
        if lodging is None:
            raise AppError(code=ErrorCode.NOT_FOUND, detail="Lodging was not found.")
        return lodging.trip_id

    if command_type in {
        SyncCommandType.CHECKLIST_ITEM_UPDATE,
        SyncCommandType.CHECKLIST_ITEM_SET_STATUS,
        SyncCommandType.CHECKLIST_ITEM_DELETE,
    }:
        cl_item = await pre_uow.execution.get_checklist_item_by_id(item_id=entity_id)
        if cl_item is None:
            raise AppError(code=ErrorCode.NOT_FOUND, detail="Checklist item was not found.")
        return cl_item.trip_id

    raise b2_val_err(
        "body.command_type", "literal_error", f"Unsupported B2 command: {command_type}"
    )


async def execute_r1_2_b2_sync_command(
    *,
    domain_uow: SyncUnitOfWork,
    command_type: SyncCommandType,
    auth_principal: Principal,
    account_id: UUID,
    entity_id: UUID,
    target_trip_id: UUID,
    base_version: int | None,
    canonical: Mapping[str, Any],
    operation_id: str,
    now: datetime,
    request_id: str | None,
    correlation_id: str | None,
    ctx: CommandExecutionContext,
    preview_token_signer: PreviewTokenSigner | None = None,
    booking_ref_protector: BookingRefProtector | None = None,
    execution_rule_set_version: str = EXECUTION_RULE_SET_VERSION,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> SyncIdempotentOutput:
    """Execute any of the 17 authoritative R1.2-B2 Sync v3 commands inside one UoW."""
    signer = (
        preview_token_signer if preview_token_signer is not None else PreviewTokenSigner.generate()
    )
    ref_protector = (
        booking_ref_protector
        if booking_ref_protector is not None
        else RedactingBookingRefProtector()
    )

    if command_type == SyncCommandType.SCHEDULE_ITEM_CREATE:
        return await _handle_schedule_item_create(
            domain_uow=domain_uow,
            auth_principal=auth_principal,
            account_id=account_id,
            entity_id=entity_id,
            target_trip_id=target_trip_id,
            canonical=canonical,
            operation_id=operation_id,
            now=now,
            request_id=request_id,
            correlation_id=correlation_id,
            ctx=ctx,
            tz_provider=tz_provider,
        )
    if command_type == SyncCommandType.SCHEDULE_ITEM_UPDATE:
        return await _handle_schedule_item_update(
            domain_uow=domain_uow,
            auth_principal=auth_principal,
            entity_id=entity_id,
            target_trip_id=target_trip_id,
            base_version=base_version or 0,
            canonical=canonical,
            operation_id=operation_id,
            now=now,
            request_id=request_id,
            correlation_id=correlation_id,
            ctx=ctx,
            tz_provider=tz_provider,
        )
    if command_type == SyncCommandType.SCHEDULE_ITEM_DELETE:
        return await _handle_schedule_item_delete(
            domain_uow=domain_uow,
            auth_principal=auth_principal,
            entity_id=entity_id,
            target_trip_id=target_trip_id,
            base_version=base_version or 0,
            canonical=canonical,
            operation_id=operation_id,
            now=now,
            request_id=request_id,
            correlation_id=correlation_id,
            ctx=ctx,
        )
    if command_type == SyncCommandType.SCHEDULE_ITEM_SET_STATUS:
        return await _handle_schedule_item_set_status(
            domain_uow=domain_uow,
            auth_principal=auth_principal,
            entity_id=entity_id,
            target_trip_id=target_trip_id,
            base_version=base_version or 0,
            canonical=canonical,
            operation_id=operation_id,
            now=now,
            request_id=request_id,
            correlation_id=correlation_id,
            ctx=ctx,
        )
    if command_type == SyncCommandType.SCHEDULE_ITEM_PIN_TOGGLE:
        return await _handle_schedule_item_pin_toggle(
            domain_uow=domain_uow,
            auth_principal=auth_principal,
            entity_id=entity_id,
            target_trip_id=target_trip_id,
            base_version=base_version or 0,
            canonical=canonical,
            operation_id=operation_id,
            now=now,
            request_id=request_id,
            correlation_id=correlation_id,
            ctx=ctx,
        )
    if command_type in {
        SyncCommandType.SCHEDULE_RIPPLE_SHIFT_APPLY,
        SyncCommandType.SCHEDULE_DISRUPTION_APPLY,
        SyncCommandType.SCHEDULE_TRANSPORT_SWITCH,
    }:
        return await _handle_execution_preview_apply(
            domain_uow=domain_uow,
            command_type=command_type,
            auth_principal=auth_principal,
            account_id=account_id,
            plan_id=entity_id,
            target_trip_id=target_trip_id,
            base_version=base_version or 0,
            canonical=canonical,
            operation_id=operation_id,
            now=now,
            request_id=request_id,
            correlation_id=correlation_id,
            ctx=ctx,
            preview_token_signer=signer,
            execution_rule_set_version=execution_rule_set_version,
            tz_provider=tz_provider,
        )
    if command_type == SyncCommandType.BOOKING_UPSERT:
        return await _handle_booking_upsert(
            domain_uow=domain_uow,
            auth_principal=auth_principal,
            account_id=account_id,
            entity_id=entity_id,
            target_trip_id=target_trip_id,
            base_version=base_version,
            canonical=canonical,
            operation_id=operation_id,
            now=now,
            request_id=request_id,
            correlation_id=correlation_id,
            ctx=ctx,
            booking_ref_protector=ref_protector,
            tz_provider=tz_provider,
        )
    if command_type == SyncCommandType.BOOKING_CANCEL:
        return await _handle_booking_cancel(
            domain_uow=domain_uow,
            auth_principal=auth_principal,
            account_id=account_id,
            entity_id=entity_id,
            target_trip_id=target_trip_id,
            base_version=base_version or 0,
            canonical=canonical,
            operation_id=operation_id,
            now=now,
            request_id=request_id,
            correlation_id=correlation_id,
            ctx=ctx,
        )
    if command_type == SyncCommandType.NEEDS_REVIEW_RESOLVE:
        return await _handle_needs_review_resolve(
            domain_uow=domain_uow,
            auth_principal=auth_principal,
            account_id=account_id,
            plan_id=entity_id,
            target_trip_id=target_trip_id,
            base_version=base_version or 0,
            canonical=canonical,
            operation_id=operation_id,
            now=now,
            request_id=request_id,
            correlation_id=correlation_id,
            ctx=ctx,
            tz_provider=tz_provider,
        )
    if command_type == SyncCommandType.LODGING_UPSERT:
        return await _handle_lodging_upsert(
            domain_uow=domain_uow,
            auth_principal=auth_principal,
            account_id=account_id,
            entity_id=entity_id,
            target_trip_id=target_trip_id,
            base_version=base_version,
            canonical=canonical,
            operation_id=operation_id,
            now=now,
            request_id=request_id,
            correlation_id=correlation_id,
            ctx=ctx,
        )
    if command_type == SyncCommandType.LODGING_DELETE:
        return await _handle_lodging_delete(
            domain_uow=domain_uow,
            auth_principal=auth_principal,
            entity_id=entity_id,
            target_trip_id=target_trip_id,
            base_version=base_version or 0,
            operation_id=operation_id,
            now=now,
            request_id=request_id,
            correlation_id=correlation_id,
            ctx=ctx,
        )
    if command_type == SyncCommandType.CHECKLIST_ITEM_CREATE:
        return await _handle_checklist_create(
            domain_uow=domain_uow,
            auth_principal=auth_principal,
            account_id=account_id,
            entity_id=entity_id,
            target_trip_id=target_trip_id,
            canonical=canonical,
            operation_id=operation_id,
            now=now,
            request_id=request_id,
            correlation_id=correlation_id,
            ctx=ctx,
        )
    if command_type == SyncCommandType.CHECKLIST_ITEM_UPDATE:
        return await _handle_checklist_update(
            domain_uow=domain_uow,
            auth_principal=auth_principal,
            account_id=account_id,
            entity_id=entity_id,
            target_trip_id=target_trip_id,
            base_version=base_version or 0,
            canonical=canonical,
            operation_id=operation_id,
            now=now,
            request_id=request_id,
            correlation_id=correlation_id,
            ctx=ctx,
        )
    if command_type == SyncCommandType.CHECKLIST_ITEM_SET_STATUS:
        return await _handle_checklist_set_status(
            domain_uow=domain_uow,
            auth_principal=auth_principal,
            account_id=account_id,
            entity_id=entity_id,
            target_trip_id=target_trip_id,
            base_version=base_version or 0,
            canonical=canonical,
            operation_id=operation_id,
            now=now,
            request_id=request_id,
            correlation_id=correlation_id,
            ctx=ctx,
        )
    if command_type == SyncCommandType.CHECKLIST_ITEM_DELETE:
        return await _handle_checklist_delete(
            domain_uow=domain_uow,
            auth_principal=auth_principal,
            account_id=account_id,
            entity_id=entity_id,
            target_trip_id=target_trip_id,
            base_version=base_version or 0,
            operation_id=operation_id,
            now=now,
            request_id=request_id,
            correlation_id=correlation_id,
            ctx=ctx,
        )
    raise b2_val_err(
        "body.command_type", "literal_error", f"Unsupported B2 command: {command_type}"
    )


# ---------------------------------------------------------------------------
# Schedule Item Handlers (5)
# ---------------------------------------------------------------------------


async def _handle_schedule_item_create(
    *,
    domain_uow: SyncUnitOfWork,
    auth_principal: Principal,
    account_id: UUID,
    entity_id: UUID,
    target_trip_id: UUID,
    canonical: Mapping[str, Any],
    operation_id: str,
    now: datetime,
    request_id: str | None,
    correlation_id: str | None,
    ctx: CommandExecutionContext,
    tz_provider: TzProvider,
) -> SyncIdempotentOutput:
    expected_plan_id = UUID(canonical["plan_id"]) if canonical.get("plan_id") else None
    trip, plan = await _lock_trip_and_plan(
        domain_uow, trip_id=target_trip_id, expected_plan_id=expected_plan_id
    )
    _check_expected_plan_revision(
        expected_versions=canonical.get("expected_versions", {}),
        trip=trip,
        plan=plan,
    )

    active_count = await domain_uow.itinerary.count_active_schedule_items_for_plan(plan_id=plan.id)
    if active_count >= MAX_SCHEDULE_ITEMS_PER_TRIP:
        raise b2_val_err(
            "body.entity_id",
            "value_error",
            (
                f"Trip schedule already has {active_count} active items "
                f"(limit {MAX_SCHEDULE_ITEMS_PER_TRIP})."
            ),
            blocking_reasons=["SCHEDULE_ITEM_LIMIT_EXCEEDED"],
        )

    leg_tz, day_trip = _validate_leg_day_and_day_trip(
        plan=plan,
        leg_key=canonical["leg_key"],
        day_index=canonical["day_index"],
        day_trip_key=canonical.get("day_trip_key"),
    )
    temporal = resolve_temporal_fields(
        time_basis=canonical["time_basis"],
        start_utc_raw=canonical.get("start_utc"),
        end_utc_raw=canonical.get("end_utc"),
        local_date_raw=canonical.get("local_date"),
        local_time_raw=canonical.get("local_time"),
        iana_timezone_raw=canonical.get("iana_timezone"),
        ambiguous_policy_raw=canonical.get("ambiguous_policy"),
        nonexistent_policy_raw=canonical.get("nonexistent_policy"),
        duration_minutes_raw=canonical.get("duration_minutes"),
        default_timezone=leg_tz,
        tz_provider=tz_provider,
    )
    _validate_day_trip_return_window(
        plan=plan,
        day_trip=day_trip,
        leg_timezone=leg_tz,
        trip=trip,
        temporal=temporal,
        tz_provider=tz_provider,
    )
    place_uuid, legacy_place_key = await _resolve_place_reference(
        domain_uow, raw_place_ref=canonical.get("place_id"), field="body.payload.place_id"
    )

    existing_by_id = await domain_uow.itinerary.get_schedule_item_by_id(item_id=entity_id)
    if existing_by_id is not None:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Schedule item identifier already exists.",
            extensions={
                "conflict_entity_type": "schedule_item",
                "conflict_entity_id": str(existing_by_id.id),
                "server_version": existing_by_id.version,
                "server_snapshot": existing_by_id.to_sync_dto(),
            },
        )
    existing_by_key = await domain_uow.itinerary.get_active_schedule_item_by_key(
        plan_id=plan.id, item_key=canonical["item_key"]
    )
    if existing_by_key is not None:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Active schedule item with this item_key already exists.",
            extensions={
                "conflict_entity_type": "schedule_item",
                "conflict_entity_id": str(existing_by_key.id),
                "server_version": existing_by_key.version,
                "server_snapshot": existing_by_key.to_sync_dto(),
            },
        )

    new_item = StoredScheduleItem(
        id=entity_id,
        plan_id=plan.id,
        trip_id=trip.id,
        scope_id=trip.scope_id,
        owner_account_id=account_id,
        item_key=canonical["item_key"],
        sort_order=active_count,
        leg_key=canonical["leg_key"],
        day_trip_key=canonical.get("day_trip_key"),
        title=canonical["title"],
        kind=cast(ScheduleItemKind, canonical["kind"]),
        fixity=cast(ScheduleFixity, canonical["fixity"]),
        plan_status="SCHEDULED",
        execution_status="PLANNED",
        day_index=canonical["day_index"],
        start_minute=temporal.start_minute,
        end_minute=temporal.end_minute,
        time_basis=temporal.time_basis,
        start_utc=temporal.start_utc,
        end_utc=temporal.end_utc,
        local_date=temporal.local_date,
        local_time=temporal.local_time,
        iana_timezone=temporal.iana_timezone,
        offset_seconds=temporal.offset_seconds,
        fold=temporal.fold,
        ambiguous_policy=temporal.ambiguous_policy,
        nonexistent_policy=temporal.nonexistent_policy,
        tzdb_version=temporal.tzdb_version,
        duration_minutes=temporal.duration_minutes,
        booking_id=None,
        booking_key=None,
        place_id=place_uuid,
        legacy_place_key=legacy_place_key,
        child_place_ids=tuple(canonical.get("child_place_ids", ())),
        participants=("owner",),
        meals_included=tuple(canonical.get("meals_included", ())),
        is_meal=canonical["is_meal"],
        is_must_go=canonical["is_must_go"],
        indoor_suitable=canonical.get("indoor_suitable"),
        dismissed_warnings=(),
        segment_transport=canonical.get("segment_transport"),
        notes=canonical["notes"],
        version=1,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    new_rev = plan.plan_revision + 1
    existing_items = await domain_uow.itinerary.list_schedule_items_for_plan(plan_id=plan.id)
    checked_item, updated_needs_review = await _evaluate_ordinary_schedule_write_conflicts(
        domain_uow=domain_uow,
        trip=trip,
        plan=plan,
        existing_items=existing_items,
        candidate_item=new_item,
        allow_needs_review=bool(canonical.get("allow_needs_review", False)),
        new_plan_revision=new_rev,
        now=now,
        tz_provider=tz_provider,
    )
    try:
        persisted = await domain_uow.itinerary.create_schedule_item(checked_item)
    except DuplicateScheduleItemIdentifierError as exc:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Schedule item identifier or item_key already exists.",
        ) from exc

    refreshed_plan = await domain_uow.itinerary.refresh_plan_projections_and_bump_revision(
        plan_id=plan.id,
        new_plan_revision=new_rev,
        new_plan_revision_id=_plan_revision_id(plan.id, new_rev),
        updated_at=now,
        updated_needs_review=updated_needs_review,
    )

    affected: list[AffectedEntityAck] = [
        await _emit_change(
            domain_uow,
            scope_id=trip.scope_id,
            entity_type="schedule_item",
            entity_id=persisted.id,
            change_type=SyncChangeType.UPSERT,
            entity_version=persisted.version,
            operation_id=operation_id,
            payload_dto=persisted.to_sync_dto(),
            deleted_at=None,
            now=now,
        ),
        await _emit_change(
            domain_uow,
            scope_id=trip.scope_id,
            entity_type="trip_plan",
            entity_id=refreshed_plan.id,
            change_type=SyncChangeType.UPSERT,
            entity_version=refreshed_plan.plan_revision,
            operation_id=operation_id,
            payload_dto=refreshed_plan.to_sync_dto(),
            deleted_at=None,
            now=now,
        ),
    ]
    if persisted.place_id is not None and persisted.leg_key is not None:
        await _reconcile_wishlist_assignments(
            domain_uow,
            trip=trip,
            plan_id=plan.id,
            touched_scopes={(persisted.place_id, persisted.leg_key)},
            backup_intent_scopes=set(),
            operation_id=operation_id,
            now=now,
            affected=affected,
        )
    await domain_uow.record_audit(
        principal=auth_principal,
        action="sync.command.schedule.item.create",
        target_type="schedule_item",
        target_id=str(persisted.id),
        before_version=None,
        after_version=persisted.version,
        request_id=request_id,
        correlation_id=correlation_id,
        operation_id=operation_id,
        metadata={
            "entity_type": "schedule_item",
            "plan_revision": refreshed_plan.plan_revision,
            "affected_count": len(affected),
        },
    )
    return _build_b2_output(
        operation_id=operation_id,
        primary_entity_type="schedule_item",
        primary_entity_id=persisted.id,
        trip=trip,
        primary_version=persisted.version,
        primary_deleted_at=None,
        affected=affected,
        now=now,
        status_code=201,
        ctx=ctx,
    )


async def _handle_schedule_item_update(
    *,
    domain_uow: SyncUnitOfWork,
    auth_principal: Principal,
    entity_id: UUID,
    target_trip_id: UUID,
    base_version: int,
    canonical: Mapping[str, Any],
    operation_id: str,
    now: datetime,
    request_id: str | None,
    correlation_id: str | None,
    ctx: CommandExecutionContext,
    tz_provider: TzProvider,
) -> SyncIdempotentOutput:
    trip, plan = await _lock_trip_and_plan(domain_uow, trip_id=target_trip_id)
    _check_expected_plan_revision(
        expected_versions=canonical.get("expected_versions", {}),
        trip=trip,
        plan=plan,
    )
    existing = await domain_uow.itinerary.get_schedule_item_for_update(item_id=entity_id)
    if existing is None or existing.trip_id != trip.id or existing.plan_id != plan.id:
        raise AppError(code=ErrorCode.NOT_FOUND, detail="Schedule item was not found.")
    if existing.deleted_at is not None or existing.version != base_version:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Schedule item version conflict; refresh and retry.",
            extensions={
                "conflict_entity_type": "schedule_item",
                "conflict_entity_id": str(existing.id),
                "server_version": existing.version,
                "server_snapshot": existing.to_sync_dto(),
                "server_bundle": _build_b2_server_bundle(trip=trip, plan=plan),
            },
        )

    patch: Mapping[str, Any] = canonical["patch"]
    if existing.fixity == "HARD_BOOKING":
        protected_touched = sorted(k for k in patch if k in _HARD_BOOKING_PROTECTED_PATCH_FIELDS)
        if protected_touched:
            raise b2_val_err(
                f"body.payload.{protected_touched[0]}",
                "value_error",
                "HardBooking timing, scope, or kind cannot be altered via schedule.item.update.",
                blocking_reasons=["HARD_BOOKING_PROTECTED"],
            )

    is_execution_only = set(patch.keys()).issubset(_EXECUTION_ONLY_PATCH_FIELDS)
    new_leg_key = patch.get("leg_key", existing.leg_key)
    new_day_index = patch.get("day_index", existing.day_index)
    new_day_trip_key = patch.get("day_trip_key", existing.day_trip_key)
    leg_tz = existing.iana_timezone or (plan.legs[0].timezone if plan.legs else "UTC")
    day_trip: StoredDayTripDestination | None = None
    if not is_execution_only and (new_leg_key is None) != (new_day_index is None):
        raise b2_val_err(
            "body.payload.leg_key" if new_leg_key is None else "body.payload.day_index",
            "value_error",
            "Both leg_key and day_index must be set together when placing a schedule item.",
            blocking_reasons=["CROSS_SCOPE_REFERENCE"],
        )
    if not is_execution_only and new_leg_key is not None and new_day_index is not None:
        leg_tz, day_trip = _validate_leg_day_and_day_trip(
            plan=plan,
            leg_key=new_leg_key,
            day_index=new_day_index,
            day_trip_key=new_day_trip_key,
        )

    temporal_keys = frozenset(
        {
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
    )
    if any(k in patch for k in temporal_keys):
        tb = patch.get("time_basis", existing.time_basis)
        s_utc_raw = (
            patch["start_utc"]
            if "start_utc" in patch
            else (
                format_utc_iso(existing.start_utc)
                if existing.start_utc is not None and tb == "FIXED_INSTANT"
                else None
            )
        )
        e_utc_raw = (
            patch["end_utc"]
            if "end_utc" in patch
            else (
                format_utc_iso(existing.end_utc)
                if existing.end_utc is not None and tb == "FIXED_INSTANT"
                else None
            )
        )
        ld_raw = (
            patch["local_date"]
            if "local_date" in patch
            else (
                existing.local_date.isoformat()
                if existing.local_date is not None and tb == "FIXED_LOCAL"
                else None
            )
        )
        lt_raw = (
            patch["local_time"]
            if "local_time" in patch
            else (
                existing.local_time.strftime("%H:%M:%S")
                if existing.local_time is not None and tb != "FIXED_INSTANT"
                else None
            )
        )
        tz_raw = patch.get("iana_timezone", existing.iana_timezone)
        amb_raw = patch.get("ambiguous_policy", existing.ambiguous_policy)
        nonex_raw = patch.get("nonexistent_policy", existing.nonexistent_policy)
        dur_raw = patch.get("duration_minutes", existing.duration_minutes)
        resolved_t = resolve_temporal_fields(
            time_basis=tb,
            start_utc_raw=s_utc_raw,
            end_utc_raw=e_utc_raw,
            local_date_raw=ld_raw,
            local_time_raw=lt_raw,
            iana_timezone_raw=tz_raw,
            ambiguous_policy_raw=amb_raw,
            nonexistent_policy_raw=nonex_raw,
            duration_minutes_raw=dur_raw,
            default_timezone=leg_tz,
            tz_provider=tz_provider,
        )
        t_updates: dict[str, Any] = {
            "time_basis": resolved_t.time_basis,
            "start_utc": resolved_t.start_utc,
            "end_utc": resolved_t.end_utc,
            "local_date": resolved_t.local_date,
            "local_time": resolved_t.local_time,
            "iana_timezone": resolved_t.iana_timezone,
            "offset_seconds": resolved_t.offset_seconds,
            "fold": resolved_t.fold,
            "ambiguous_policy": resolved_t.ambiguous_policy,
            "nonexistent_policy": resolved_t.nonexistent_policy,
            "tzdb_version": resolved_t.tzdb_version,
            "duration_minutes": resolved_t.duration_minutes,
            "start_minute": resolved_t.start_minute,
            "end_minute": resolved_t.end_minute,
        }
    else:
        t_updates = {}

    new_place_id = existing.place_id
    new_legacy_place = existing.legacy_place_key
    if "place_id" in patch:
        new_place_id, new_legacy_place = await _resolve_place_reference(
            domain_uow, raw_place_ref=patch["place_id"], field="body.payload.place_id"
        )

    updated = replace(
        existing,
        title=patch.get("title", existing.title),
        kind=cast(ScheduleItemKind, patch.get("kind", existing.kind)),
        leg_key=new_leg_key,
        day_trip_key=new_day_trip_key,
        day_index=new_day_index,
        place_id=new_place_id,
        legacy_place_key=new_legacy_place,
        child_place_ids=(
            tuple(patch["child_place_ids"])
            if "child_place_ids" in patch
            else existing.child_place_ids
        ),
        meals_included=(
            tuple(patch["meals_included"]) if "meals_included" in patch else existing.meals_included
        ),
        is_meal=patch.get("is_meal", existing.is_meal),
        is_must_go=patch.get("is_must_go", existing.is_must_go),
        indoor_suitable=patch.get("indoor_suitable", existing.indoor_suitable),
        notes=patch.get("notes", existing.notes),
        segment_transport=patch.get("segment_transport", existing.segment_transport),
        dismissed_warnings=(
            tuple(patch["dismissed_warnings"])
            if "dismissed_warnings" in patch
            else existing.dismissed_warnings
        ),
        version=existing.version + 1,
        updated_at=now,
        **t_updates,
    )
    updated_needs_review: list[StoredNeedsReviewEntry] | None = None
    item_to_save = updated
    if not is_execution_only:
        _validate_day_trip_return_window(
            plan=plan,
            day_trip=day_trip,
            leg_timezone=leg_tz,
            trip=trip,
            item=updated,
            tz_provider=tz_provider,
        )
        existing_items = await domain_uow.itinerary.list_schedule_items_for_plan(plan_id=plan.id)
        item_to_save, updated_needs_review = await _evaluate_ordinary_schedule_write_conflicts(
            domain_uow=domain_uow,
            trip=trip,
            plan=plan,
            existing_items=existing_items,
            candidate_item=updated,
            allow_needs_review=bool(canonical.get("allow_needs_review", False)),
            new_plan_revision=plan.plan_revision + 1,
            now=now,
            tz_provider=tz_provider,
            patch_keys=frozenset(patch.keys()),
        )
    persisted = await domain_uow.itinerary.update_schedule_item(item_to_save)

    affected: list[AffectedEntityAck] = [
        await _emit_change(
            domain_uow,
            scope_id=trip.scope_id,
            entity_type="schedule_item",
            entity_id=persisted.id,
            change_type=SyncChangeType.UPSERT,
            entity_version=persisted.version,
            operation_id=operation_id,
            payload_dto=persisted.to_sync_dto(),
            deleted_at=None,
            now=now,
        )
    ]
    effective_plan_rev = plan.plan_revision
    if not is_execution_only:
        new_rev = plan.plan_revision + 1
        refreshed_plan = await domain_uow.itinerary.refresh_plan_projections_and_bump_revision(
            plan_id=plan.id,
            new_plan_revision=new_rev,
            new_plan_revision_id=_plan_revision_id(plan.id, new_rev),
            updated_at=now,
            updated_needs_review=updated_needs_review,
        )
        effective_plan_rev = refreshed_plan.plan_revision
        affected.append(
            await _emit_change(
                domain_uow,
                scope_id=trip.scope_id,
                entity_type="trip_plan",
                entity_id=refreshed_plan.id,
                change_type=SyncChangeType.UPSERT,
                entity_version=refreshed_plan.plan_revision,
                operation_id=operation_id,
                payload_dto=refreshed_plan.to_sync_dto(),
                deleted_at=None,
                now=now,
            )
        )
        if (
            existing.place_id != persisted.place_id
            or existing.leg_key != persisted.leg_key
            or existing.plan_status != persisted.plan_status
        ):
            touched_wl: set[tuple[UUID, str]] = set()
            if existing.place_id is not None and existing.leg_key is not None:
                touched_wl.add((existing.place_id, existing.leg_key))
            if persisted.place_id is not None and persisted.leg_key is not None:
                touched_wl.add((persisted.place_id, persisted.leg_key))
            await _reconcile_wishlist_assignments(
                domain_uow,
                trip=trip,
                plan_id=plan.id,
                touched_scopes=touched_wl,
                backup_intent_scopes=set(),
                operation_id=operation_id,
                now=now,
                affected=affected,
            )

    await domain_uow.record_audit(
        principal=auth_principal,
        action="sync.command.schedule.item.update",
        target_type="schedule_item",
        target_id=str(persisted.id),
        before_version=existing.version,
        after_version=persisted.version,
        request_id=request_id,
        correlation_id=correlation_id,
        operation_id=operation_id,
        metadata={
            "entity_type": "schedule_item",
            "plan_revision": effective_plan_rev,
            "affected_count": len(affected),
        },
    )
    return _build_b2_output(
        operation_id=operation_id,
        primary_entity_type="schedule_item",
        primary_entity_id=persisted.id,
        trip=trip,
        primary_version=persisted.version,
        primary_deleted_at=None,
        affected=affected,
        now=now,
        status_code=200,
        ctx=ctx,
    )


async def _handle_schedule_item_delete(
    *,
    domain_uow: SyncUnitOfWork,
    auth_principal: Principal,
    entity_id: UUID,
    target_trip_id: UUID,
    base_version: int,
    canonical: Mapping[str, Any],
    operation_id: str,
    now: datetime,
    request_id: str | None,
    correlation_id: str | None,
    ctx: CommandExecutionContext,
) -> SyncIdempotentOutput:
    trip, plan = await _lock_trip_and_plan(domain_uow, trip_id=target_trip_id)
    _check_expected_plan_revision(
        expected_versions=canonical.get("expected_versions", {}),
        trip=trip,
        plan=plan,
    )
    existing = await domain_uow.itinerary.get_schedule_item_for_update(item_id=entity_id)
    if existing is None or existing.trip_id != trip.id or existing.plan_id != plan.id:
        raise AppError(code=ErrorCode.NOT_FOUND, detail="Schedule item was not found.")
    if existing.deleted_at is not None or existing.version != base_version:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Schedule item version conflict; refresh and retry.",
            extensions={
                "conflict_entity_type": "schedule_item",
                "conflict_entity_id": str(existing.id),
                "server_version": existing.version,
                "server_snapshot": existing.to_sync_dto(),
                "server_bundle": _build_b2_server_bundle(trip=trip, plan=plan),
            },
        )
    if existing.fixity == "HARD_BOOKING" or existing.booking_id is not None:
        raise b2_val_err(
            "body.entity_id",
            "value_error",
            "HardBooking schedule item cannot be deleted directly; use booking.cancel.",
            blocking_reasons=["HARD_BOOKING_PROTECTED"],
        )

    deleted_item = replace(
        existing,
        deleted_at=now,
        version=existing.version + 1,
        updated_at=now,
    )
    persisted = await domain_uow.itinerary.update_schedule_item(deleted_item)
    new_rev = plan.plan_revision + 1
    refreshed_plan = await domain_uow.itinerary.refresh_plan_projections_and_bump_revision(
        plan_id=plan.id,
        new_plan_revision=new_rev,
        new_plan_revision_id=_plan_revision_id(plan.id, new_rev),
        updated_at=now,
    )

    affected: list[AffectedEntityAck] = [
        await _emit_change(
            domain_uow,
            scope_id=trip.scope_id,
            entity_type="schedule_item",
            entity_id=persisted.id,
            change_type=SyncChangeType.TOMBSTONE,
            entity_version=persisted.version,
            operation_id=operation_id,
            payload_dto=persisted.to_tombstone_dto(),
            deleted_at=persisted.deleted_at,
            now=now,
        ),
        await _emit_change(
            domain_uow,
            scope_id=trip.scope_id,
            entity_type="trip_plan",
            entity_id=refreshed_plan.id,
            change_type=SyncChangeType.UPSERT,
            entity_version=refreshed_plan.plan_revision,
            operation_id=operation_id,
            payload_dto=refreshed_plan.to_sync_dto(),
            deleted_at=None,
            now=now,
        ),
    ]
    if existing.place_id is not None and existing.leg_key is not None:
        del_scope = {(existing.place_id, existing.leg_key)}
        await _reconcile_wishlist_assignments(
            domain_uow,
            trip=trip,
            plan_id=plan.id,
            touched_scopes=del_scope,
            backup_intent_scopes=del_scope if canonical.get("return_to_backup", True) else set(),
            operation_id=operation_id,
            now=now,
            affected=affected,
        )

    await domain_uow.record_audit(
        principal=auth_principal,
        action="sync.command.schedule.item.delete",
        target_type="schedule_item",
        target_id=str(persisted.id),
        before_version=existing.version,
        after_version=persisted.version,
        request_id=request_id,
        correlation_id=correlation_id,
        operation_id=operation_id,
        metadata={
            "entity_type": "schedule_item",
            "plan_revision": refreshed_plan.plan_revision,
            "affected_count": len(affected),
        },
    )
    return _build_b2_output(
        operation_id=operation_id,
        primary_entity_type="schedule_item",
        primary_entity_id=persisted.id,
        trip=trip,
        primary_version=persisted.version,
        primary_deleted_at=persisted.deleted_at,
        affected=affected,
        now=now,
        status_code=200,
        ctx=ctx,
    )


async def _handle_schedule_item_set_status(
    *,
    domain_uow: SyncUnitOfWork,
    auth_principal: Principal,
    entity_id: UUID,
    target_trip_id: UUID,
    base_version: int,
    canonical: Mapping[str, Any],
    operation_id: str,
    now: datetime,
    request_id: str | None,
    correlation_id: str | None,
    ctx: CommandExecutionContext,
) -> SyncIdempotentOutput:
    """Pure execution-only status update: bumps item.version without bumping plan_revision."""
    trip, plan = await _lock_trip_and_plan(domain_uow, trip_id=target_trip_id)
    existing = await domain_uow.itinerary.get_schedule_item_for_update(item_id=entity_id)
    if existing is None or existing.trip_id != trip.id or existing.plan_id != plan.id:
        raise AppError(code=ErrorCode.NOT_FOUND, detail="Schedule item was not found.")
    active_leg_keys = {lg.leg_key for lg in plan.legs}
    if (
        existing.deleted_at is not None
        or existing.version != base_version
        or (existing.leg_key is not None and existing.leg_key not in active_leg_keys)
    ):
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Schedule item is stale, tombstoned, or its leg was removed; refresh and retry.",
            extensions={
                "conflict_entity_type": "schedule_item",
                "conflict_entity_id": str(existing.id),
                "server_version": existing.version,
                "server_snapshot": existing.to_sync_dto(),
                "server_bundle": _build_b2_server_bundle(trip=trip, plan=plan),
            },
        )

    new_status = cast(ScheduleExecutionStatus, canonical["execution_status"])
    updated = replace(
        existing,
        execution_status=new_status,
        version=existing.version + 1,
        updated_at=now,
    )
    persisted = await domain_uow.itinerary.update_schedule_item(updated)

    affected: list[AffectedEntityAck] = [
        await _emit_change(
            domain_uow,
            scope_id=trip.scope_id,
            entity_type="schedule_item",
            entity_id=persisted.id,
            change_type=SyncChangeType.UPSERT,
            entity_version=persisted.version,
            operation_id=operation_id,
            payload_dto=persisted.to_sync_dto(),
            deleted_at=None,
            now=now,
        )
    ]
    if existing.place_id is not None and existing.leg_key is not None:
        is_skip_backup = new_status == "SKIPPED" and bool(canonical.get("return_to_backup", False))
        is_unskip = existing.execution_status == "SKIPPED" and new_status != "SKIPPED"
        if is_skip_backup or is_unskip:
            st_scope = {(existing.place_id, existing.leg_key)}
            await _reconcile_wishlist_assignments(
                domain_uow,
                trip=trip,
                plan_id=plan.id,
                touched_scopes=st_scope,
                backup_intent_scopes=st_scope if is_skip_backup else set(),
                operation_id=operation_id,
                now=now,
                affected=affected,
            )

    await domain_uow.record_audit(
        principal=auth_principal,
        action="sync.command.schedule.item.set_status",
        target_type="schedule_item",
        target_id=str(persisted.id),
        before_version=existing.version,
        after_version=persisted.version,
        request_id=request_id,
        correlation_id=correlation_id,
        operation_id=operation_id,
        metadata={
            "entity_type": "schedule_item",
            "plan_revision": plan.plan_revision,
            "affected_count": len(affected),
        },
    )
    return _build_b2_output(
        operation_id=operation_id,
        primary_entity_type="schedule_item",
        primary_entity_id=persisted.id,
        trip=trip,
        primary_version=persisted.version,
        primary_deleted_at=None,
        affected=affected,
        now=now,
        status_code=200,
        ctx=ctx,
    )


async def _handle_schedule_item_pin_toggle(
    *,
    domain_uow: SyncUnitOfWork,
    auth_principal: Principal,
    entity_id: UUID,
    target_trip_id: UUID,
    base_version: int,
    canonical: Mapping[str, Any],
    operation_id: str,
    now: datetime,
    request_id: str | None,
    correlation_id: str | None,
    ctx: CommandExecutionContext,
) -> SyncIdempotentOutput:
    trip, plan = await _lock_trip_and_plan(domain_uow, trip_id=target_trip_id)
    _check_expected_plan_revision(
        expected_versions=canonical.get("expected_versions", {}),
        trip=trip,
        plan=plan,
    )
    existing = await domain_uow.itinerary.get_schedule_item_for_update(item_id=entity_id)
    if existing is None or existing.trip_id != trip.id or existing.plan_id != plan.id:
        raise AppError(code=ErrorCode.NOT_FOUND, detail="Schedule item was not found.")
    if existing.deleted_at is not None or existing.version != base_version:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Schedule item version conflict; refresh and retry.",
            extensions={
                "conflict_entity_type": "schedule_item",
                "conflict_entity_id": str(existing.id),
                "server_version": existing.version,
                "server_snapshot": existing.to_sync_dto(),
                "server_bundle": _build_b2_server_bundle(trip=trip, plan=plan),
            },
        )
    if existing.fixity == "HARD_BOOKING":
        raise b2_val_err(
            "body.entity_id",
            "value_error",
            "HardBooking fixity cannot be toggled via schedule.item.pin_toggle.",
            blocking_reasons=["HARD_BOOKING_PROTECTED"],
        )

    new_fixity: ScheduleFixity = "PINNED" if canonical["pinned"] else "FLEXIBLE"
    updated = replace(
        existing,
        fixity=new_fixity,
        version=existing.version + 1,
        updated_at=now,
    )
    persisted = await domain_uow.itinerary.update_schedule_item(updated)
    new_rev = plan.plan_revision + 1
    refreshed_plan = await domain_uow.itinerary.refresh_plan_projections_and_bump_revision(
        plan_id=plan.id,
        new_plan_revision=new_rev,
        new_plan_revision_id=_plan_revision_id(plan.id, new_rev),
        updated_at=now,
    )

    affected: list[AffectedEntityAck] = [
        await _emit_change(
            domain_uow,
            scope_id=trip.scope_id,
            entity_type="schedule_item",
            entity_id=persisted.id,
            change_type=SyncChangeType.UPSERT,
            entity_version=persisted.version,
            operation_id=operation_id,
            payload_dto=persisted.to_sync_dto(),
            deleted_at=None,
            now=now,
        ),
        await _emit_change(
            domain_uow,
            scope_id=trip.scope_id,
            entity_type="trip_plan",
            entity_id=refreshed_plan.id,
            change_type=SyncChangeType.UPSERT,
            entity_version=refreshed_plan.plan_revision,
            operation_id=operation_id,
            payload_dto=refreshed_plan.to_sync_dto(),
            deleted_at=None,
            now=now,
        ),
    ]
    await domain_uow.record_audit(
        principal=auth_principal,
        action="sync.command.schedule.item.pin_toggle",
        target_type="schedule_item",
        target_id=str(persisted.id),
        before_version=existing.version,
        after_version=persisted.version,
        request_id=request_id,
        correlation_id=correlation_id,
        operation_id=operation_id,
        metadata={
            "entity_type": "schedule_item",
            "plan_revision": refreshed_plan.plan_revision,
            "affected_count": len(affected),
        },
    )
    return _build_b2_output(
        operation_id=operation_id,
        primary_entity_type="schedule_item",
        primary_entity_id=persisted.id,
        trip=trip,
        primary_version=persisted.version,
        primary_deleted_at=None,
        affected=affected,
        now=now,
        status_code=200,
        ctx=ctx,
    )


# ---------------------------------------------------------------------------
# Preview-Backed Execution Apply Handlers (3)
# ---------------------------------------------------------------------------


async def _handle_execution_preview_apply(
    *,
    domain_uow: SyncUnitOfWork,
    command_type: SyncCommandType,
    auth_principal: Principal,
    account_id: UUID,
    plan_id: UUID,
    target_trip_id: UUID,
    base_version: int,
    canonical: Mapping[str, Any],
    operation_id: str,
    now: datetime,
    request_id: str | None,
    correlation_id: str | None,
    ctx: CommandExecutionContext,
    preview_token_signer: PreviewTokenSigner,
    execution_rule_set_version: str,
    tz_provider: TzProvider,
) -> SyncIdempotentOutput:
    trip, plan = await _lock_trip_and_plan(
        domain_uow, trip_id=target_trip_id, expected_plan_id=plan_id
    )
    budget = await domain_uow.finance.get_budget_state_by_trip_id_for_update(trip_id=trip.id)
    bookings = await domain_uow.itinerary.list_bookings_for_plan(plan_id=plan.id)
    items = await domain_uow.itinerary.list_schedule_items_for_plan(plan_id=plan.id)
    places = await domain_uow.places.list_visible_places()
    wishlist = await domain_uow.places.list_wishlist_items_for_trip(trip_id=trip.id)

    _, manual_travel = parse_manual_travel_estimates(canonical.get("manual_travel_estimates"))
    _, manual_avail = parse_manual_place_availabilities(
        canonical.get("manual_place_availabilities")
    )
    _, manual_overrides = parse_manual_opening_overrides(canonical.get("manual_opening_overrides"))

    preferred_leg_id: str | None = None
    if command_type == SyncCommandType.SCHEDULE_RIPPLE_SHIFT_APPLY:
        _, ripple_req = parse_ripple_shift_request(canonical["request"])
        if ripple_req.scope_day_trip_id is not None:
            validate_day_trip_scope_for_plan(
                plan=plan,
                leg_key=ripple_req.scope_leg_id,
                day_index=ripple_req.scope_day_index,
                day_trip_key=ripple_req.scope_day_trip_id,
                field_prefix="body.payload.request",
                day_trip_field="scope_day_trip_id",
            )
        preview_kind: PreviewTokenKind = "ripple_shift"
        disruption_req = None
        transport_req = None
    elif command_type == SyncCommandType.SCHEDULE_DISRUPTION_APPLY:
        _, disruption_req = parse_disruption_recovery_request(canonical["request"])
        if disruption_req.scope_day_trip_id is not None:
            validate_day_trip_scope_for_plan(
                plan=plan,
                leg_key=disruption_req.scope_leg_id,
                day_index=disruption_req.scope_day_index,
                day_trip_key=disruption_req.scope_day_trip_id,
                field_prefix="body.payload.request",
                day_trip_field="scope_day_trip_id",
            )
        preferred_leg_id = disruption_req.scope_leg_id
        preview_kind = "disruption_recovery"
        ripple_req = None
        transport_req = None
    else:
        _, transport_req = parse_transport_switch_request(canonical["request"])
        preview_kind = "transport_switch"
        ripple_req = None
        disruption_req = None

    try:
        exec_ctx = build_authoritative_execution_context(
            trip=trip,
            plan=plan,
            bookings=bookings,
            schedule_items=items,
            places=places,
            wishlist_items=wishlist,
            manual_travel_estimates=manual_travel,
            manual_place_availabilities=manual_avail,
            manual_opening_overrides=manual_overrides,
            preferred_scope_leg_id=preferred_leg_id,
            tz_provider=tz_provider,
        )
        fresh_preview: RippleShiftPreview | DisruptionRecoveryPreview | TransportSwitchPreview
        if ripple_req is not None:
            fresh_preview, proposed_ctx = preview_ripple_shift_with_context(
                exec_ctx, ripple_req, tz_provider=tz_provider
            )
        elif disruption_req is not None:
            fresh_preview, proposed_ctx = preview_disruption_recovery_with_context(
                exec_ctx, disruption_req, tz_provider=tz_provider
            )
        elif transport_req is not None:
            fresh_preview, proposed_ctx = preview_transport_switch_with_context(
                exec_ctx, transport_req, tz_provider=tz_provider
            )
        else:
            raise RuntimeError(f"Unexpected execution apply command type: {command_type}")
        dt_violations, dt_unresolved = find_day_trip_return_window_violations(
            trip=trip,
            plan=plan,
            existing_items=items,
            before_context=exec_ctx,
            proposed_context=proposed_ctx,
            tz_provider=tz_provider,
        )
        fresh_preview = apply_day_trip_return_window_to_preview(
            fresh_preview, dt_violations, dt_unresolved
        )
    except ExecutionDomainError as exc:
        raise map_execution_domain_error(exc, field="body.payload.request") from exc

    expires_at = now + timedelta(seconds=DEFAULT_PREVIEW_TTL_SECONDS)
    fresh_token = preview_token_signer.sign(
        PreviewTokenClaims(
            kind=preview_kind,
            account_id=str(account_id),
            trip_id=str(trip.id),
            entity_id=str(plan.id),
            base_revision=plan.plan_revision,
            rule_set_version=execution_rule_set_version,
            preview_input_hash=fresh_preview.preview_input_hash,
            expires_at_utc=expires_at,
        )
    )
    fresh_serialized = fresh_preview.to_canonical_dict()
    fresh_serialized["rule_set_version"] = execution_rule_set_version
    fresh_serialized["preview_token"] = fresh_token
    fresh_serialized["expires_at_utc"] = format_utc_iso(expires_at)

    # Check staleness/mismatch BEFORE applying any write.
    repreview_reasons: list[str] = []
    if canonical["rule_set_version"] != execution_rule_set_version:
        repreview_reasons.append("RULE_SET_VERSION_MISMATCH")
    if base_version != plan.plan_revision:
        repreview_reasons.append("STALE_PREVIEW_REVISION")
    exp_versions: Mapping[str, int] = canonical.get("expected_versions", {})
    if "trip_version" in exp_versions and exp_versions["trip_version"] != trip.version:
        repreview_reasons.append("STALE_TRIP_VERSION")
    if (
        "budget_version" in exp_versions
        and budget is not None
        and exp_versions["budget_version"] != budget.version
    ):
        repreview_reasons.append("STALE_BUDGET_VERSION")
    token_err = _verify_preview_token_if_present(
        preview_token_signer,
        raw_token=canonical.get("preview_token"),
        expected_kind=preview_kind,
        account_id=str(account_id),
        trip_id=trip.id,
        plan_id=plan.id,
        current_plan_revision=plan.plan_revision,
        expected_rule_set_version=execution_rule_set_version,
        expected_hash=fresh_preview.preview_input_hash,
        now=now,
    )
    if token_err is not None:
        repreview_reasons.append(token_err)
    if canonical["preview_input_hash"] != fresh_preview.preview_input_hash:
        repreview_reasons.append("PREVIEW_HASH_MISMATCH")

    if repreview_reasons:
        raise AppError(
            code=ErrorCode.REPREVIEW_REQUIRED,
            detail=(
                "Execution preview is stale or mismatched against current server state; "
                "re-preview required."
            ),
            extensions={
                "conflict_entity_type": "trip_plan",
                "conflict_entity_id": str(plan.id),
                "current_plan_revision": plan.plan_revision,
                "rule_set_version": execution_rule_set_version,
                "blocking_reasons": sorted(set(repreview_reasons)),
                "impact_preview": fresh_serialized,
                "server_bundle": _build_b2_server_bundle(
                    trip=trip,
                    plan=plan,
                    budget=budget,
                    bookings=bookings,
                    schedule_items=items,
                ),
            },
        )

    if dt_unresolved:
        first_u = dt_unresolved[0]
        unres_reasons = sorted({"UNRESOLVED_DST_TIME", *(u.dst_status for u in dt_unresolved)})
        unres_sources = sorted({u.source_item_id for u in dt_unresolved})
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            detail=(
                f"Day-Trip cutoff '{first_u.source_item_id}' at {first_u.cutoff_hhmm} on "
                f"{first_u.reference_date.isoformat()} in {first_u.leg_timezone} requires an "
                f"explicit DST resolution ({first_u.dst_status})."
            ),
            validation_issues=(
                {
                    "field": "body.payload.request",
                    "code": first_u.dst_status.lower(),
                    "message": (
                        f"Day-Trip cutoff '{first_u.source_item_id}' requires explicit DST "
                        f"resolution ({first_u.dst_status}) before applying execution changes."
                    ),
                },
            ),
            extensions={
                "rule_set_version": execution_rule_set_version,
                "blocking_reasons": unres_reasons,
                "required_decisions": unres_sources,
                "impact_preview": fresh_serialized,
            },
        )

    if dt_violations:
        first_v = dt_violations[0]
        offending_ids = [v.item_key for v in dt_violations]
        raise AppError(
            code=ErrorCode.VALIDATION_ERROR,
            detail=(
                f"Execution change exceeds Day-Trip '{first_v.day_trip_key}' return cutoff "
                f"{first_v.cutoff_hhmm} in {first_v.leg_timezone} for item(s): "
                f"{', '.join(offending_ids)}."
            ),
            validation_issues=(
                {
                    "field": "body.payload.request",
                    "code": "value_error",
                    "message": (
                        f"Proposed item(s) {', '.join(offending_ids)} exceed Day-Trip "
                        f"'{first_v.day_trip_key}' return cutoff {first_v.cutoff_hhmm} "
                        f"in {first_v.leg_timezone}."
                    ),
                },
            ),
            extensions={
                "rule_set_version": execution_rule_set_version,
                "blocking_reasons": ["DAY_TRIP_RETURN_WINDOW_EXCEEDED"],
                "required_decisions": offending_ids,
                "impact_preview": fresh_serialized,
            },
        )

    # Execute pure B1 Phase-2 apply (fail-closed on unresolved DST / missing decisions / detach).
    try:
        if ripple_req is not None and isinstance(fresh_preview, RippleShiftPreview):
            apply_res = apply_ripple_shift(
                exec_ctx, ripple_req, fresh_preview, tz_provider=tz_provider
            )
        elif disruption_req is not None and isinstance(fresh_preview, DisruptionRecoveryPreview):
            apply_res = apply_disruption_recovery(
                exec_ctx, disruption_req, fresh_preview, tz_provider=tz_provider
            )
        elif transport_req is not None and isinstance(fresh_preview, TransportSwitchPreview):
            apply_res = apply_transport_switch(
                exec_ctx, transport_req, fresh_preview, tz_provider=tz_provider
            )
        else:
            raise RuntimeError(f"Mismatched execution apply preview for {command_type}")
    except ExecutionDomainError as exc:
        raise map_execution_domain_error(exc, field="body.payload.request") from exc

    # Build segment_transport override map for SEGMENT_TRANSPORT_UPDATE effects.
    seg_overrides: dict[str, dict[str, Any]] = {}
    if transport_req is not None and isinstance(fresh_preview, TransportSwitchPreview):
        seg_overrides[transport_req.to_item_id] = {
            "from_item_id": transport_req.from_item_id,
            "mode": transport_req.new_mode,
            "planned_mode": transport_req.planned_mode,
            "duration_minutes": fresh_preview.new_duration_minutes,
            "cost_minor": fresh_preview.new_cost_trip_minor_str,
            "cost_currency": (
                trip.base_currency if fresh_preview.new_cost_trip_minor_str is not None else None
            ),
            "source": "MANUAL_OVERRIDE",
        }

    places_by_str: dict[str, StoredPlace] = {str(p.id): p for p in places if p.deleted_at is None}
    _, changed_items = apply_b1_context_to_stored_items(
        existing_items=items,
        updated_context=apply_res.updated_context,
        now=now,
        places_by_str=places_by_str,
        segment_transport_overrides=seg_overrides or None,
        tz_provider=tz_provider,
    )

    # Defense-in-depth: validate every active projected Day-Trip item before any DB write.
    dt_by_key_apply = {dt.day_trip_key: dt for dt in plan.day_trips}
    leg_tz_apply = {lg.leg_key: lg.timezone for lg in plan.legs}
    for ch_it in changed_items:
        if (
            ch_it.deleted_at is None
            and ch_it.plan_status in ("SCHEDULED", "NEEDS_REVIEW")
            and ch_it.execution_status != "SKIPPED"
            and ch_it.day_trip_key is not None
        ):
            ch_dt = dt_by_key_apply.get(ch_it.day_trip_key)
            ch_tz = (
                leg_tz_apply.get(ch_dt.base_leg_key, ch_it.iana_timezone or "UTC")
                if ch_dt is not None
                else (ch_it.iana_timezone or "UTC")
            )
            _validate_day_trip_return_window(
                plan=plan,
                day_trip=ch_dt,
                leg_timezone=ch_tz,
                trip=trip,
                item=ch_it,
                field_prefix="body.payload.request",
                tz_provider=tz_provider,
            )

    changed_items_by_key: dict[str, StoredScheduleItem] = {it.item_key: it for it in changed_items}
    existing_items_by_key: dict[str, StoredScheduleItem] = {it.item_key: it for it in items}
    bookings_by_key: dict[str, StoredBooking] = {bk.booking_key: bk for bk in bookings}

    # Process ProposedDomainEffects transactionally.
    updated_needs_review: list[StoredNeedsReviewEntry] = list(plan.needs_review)
    existing_nr_keys = {nr.entry_key for nr in updated_needs_review}
    changed_bookings: dict[UUID, StoredBooking] = {}
    touched_wishlist_scopes: set[tuple[UUID, str]] = set()
    backup_intent_scopes: set[tuple[UUID, str]] = set()
    has_budget_cost_impact = False
    has_booking_detach_intent = False

    for eff in apply_res.proposed_effects:
        eff_details = dict(eff.details)
        if eff.effect_type == "BACKUP_RETURN":
            place_str = str(eff_details.get("place_id") or eff.target_id)
            leg_k = str(eff_details["leg_id"]) if eff_details.get("leg_id") else None
            if place_str in places_by_str and leg_k is not None:
                scope_pair = (places_by_str[place_str].id, leg_k)
                touched_wishlist_scopes.add(scope_pair)
                backup_intent_scopes.add(scope_pair)
        elif eff.effect_type == "BACKUP_SWAP":
            repl_str = str(eff_details.get("replacement_place_id") or "")
            prev_str = str(eff_details.get("previous_place_id") or "")
            target_item = changed_items_by_key.get(eff.target_id) or existing_items_by_key.get(
                eff.target_id
            )
            leg_k = target_item.leg_key if target_item is not None else None
            if repl_str in places_by_str and leg_k is not None:
                touched_wishlist_scopes.add((places_by_str[repl_str].id, leg_k))
            if prev_str in places_by_str and leg_k is not None:
                touched_wishlist_scopes.add((places_by_str[prev_str].id, leg_k))
        elif eff.effect_type == "BUDGET_COST_IMPACT":
            has_budget_cost_impact = True
        elif eff.effect_type == "BOOKING_DETACH_INTENT":
            has_booking_detach_intent = True
            # Never auto-cancel external vendor; detach to NEEDS_REVIEW locally with audit.
            bk_key = str(eff_details.get("booking_id") or eff.target_id)
            target_bk = bookings_by_key.get(bk_key)
            if target_bk is not None and target_bk.status == "ACTIVE":
                detached_bk = replace(
                    target_bk,
                    status="NEEDS_REVIEW",
                    version=target_bk.version + 1,
                    updated_at=now,
                )
                changed_bookings[detached_bk.id] = detached_bk
                nr_key = f"detach:{target_bk.booking_key}:{plan.plan_revision + 1}"
                if nr_key not in existing_nr_keys:
                    existing_nr_keys.add(nr_key)
                    updated_needs_review.append(
                        StoredNeedsReviewEntry(
                            id=uuid4(),
                            plan_id=plan.id,
                            entry_key=nr_key,
                            source_kind="HARD_BOOKING",
                            source_id=target_bk.booking_key,
                            reason=eff.reason_code,
                            original_target_id=target_bk.target_id,
                            resolution_status="OPEN",
                            resolved_at=None,
                        )
                    )
                for it in items:
                    if it.booking_id == target_bk.id or it.booking_key == target_bk.booking_key:
                        curr = changed_items_by_key.get(it.item_key, it)
                        if curr.plan_status != "NEEDS_REVIEW":
                            changed_items_by_key[it.item_key] = replace(
                                curr,
                                plan_status="NEEDS_REVIEW",
                                version=(
                                    curr.version
                                    if it.item_key in changed_items_by_key
                                    else curr.version + 1
                                ),
                                updated_at=now,
                            )
        elif eff.effect_type == "NEEDS_REVIEW_FLAG":
            item_k = str(eff_details.get("item_id") or eff.target_id)
            base_it = changed_items_by_key.get(item_k) or existing_items_by_key.get(item_k)
            if base_it is not None and base_it.plan_status != "NEEDS_REVIEW":
                changed_items_by_key[item_k] = replace(
                    base_it,
                    plan_status="NEEDS_REVIEW",
                    version=(
                        base_it.version if item_k in changed_items_by_key else base_it.version + 1
                    ),
                    updated_at=now,
                )
            nr_key = f"item_review:{item_k}:{plan.plan_revision + 1}"
            if nr_key not in existing_nr_keys:
                existing_nr_keys.add(nr_key)
                updated_needs_review.append(
                    StoredNeedsReviewEntry(
                        id=uuid4(),
                        plan_id=plan.id,
                        entry_key=nr_key,
                        source_kind="SCHEDULE_ITEM",
                        source_id=item_k,
                        reason=eff.reason_code,
                        original_target_id=((base_it.leg_key or "") if base_it is not None else ""),
                        resolution_status="OPEN",
                        resolved_at=None,
                    )
                )

    for item_k, new_it in changed_items_by_key.items():
        old_it = existing_items_by_key.get(item_k)
        visit_changed = old_it is None or (
            old_it.place_id != new_it.place_id
            or old_it.leg_key != new_it.leg_key
            or old_it.plan_status != new_it.plan_status
            or old_it.execution_status != new_it.execution_status
        )
        if (
            old_it is not None
            and old_it.place_id is not None
            and old_it.leg_key is not None
            and visit_changed
        ):
            touched_wishlist_scopes.add((old_it.place_id, old_it.leg_key))
        if new_it.place_id is not None and new_it.leg_key is not None and visit_changed:
            touched_wishlist_scopes.add((new_it.place_id, new_it.leg_key))

    affected: list[AffectedEntityAck] = []

    for bk_to_save in sorted(changed_bookings.values(), key=lambda b: str(b.id)):
        persisted_bk = await domain_uow.itinerary.update_booking(bk_to_save)
        affected.append(
            await _emit_change(
                domain_uow,
                scope_id=trip.scope_id,
                entity_type="booking",
                entity_id=persisted_bk.id,
                change_type=SyncChangeType.UPSERT,
                entity_version=persisted_bk.version,
                operation_id=operation_id,
                payload_dto=persisted_bk.to_sync_dto(),
                deleted_at=None,
                now=now,
            )
        )

    for item_to_save in sorted(changed_items_by_key.values(), key=lambda x: str(x.id)):
        persisted_it = await domain_uow.itinerary.update_schedule_item(item_to_save)
        affected.append(
            await _emit_change(
                domain_uow,
                scope_id=trip.scope_id,
                entity_type="schedule_item",
                entity_id=persisted_it.id,
                change_type=SyncChangeType.UPSERT,
                entity_version=persisted_it.version,
                operation_id=operation_id,
                payload_dto=persisted_it.to_sync_dto(),
                deleted_at=None,
                now=now,
            )
        )

    if (
        has_budget_cost_impact
        and budget is not None
        and transport_req is not None
        and isinstance(fresh_preview, TransportSwitchPreview)
    ):
        from_it = existing_items_by_key.get(transport_req.from_item_id)
        to_it = changed_items_by_key.get(
            transport_req.to_item_id, existing_items_by_key.get(transport_req.to_item_id)
        )
        await _prepare_and_persist_transport_switch_budget_impact(
            domain_uow,
            trip=trip,
            plan=plan,
            budget=budget,
            account_id=account_id,
            transport_req=transport_req,
            fresh_preview=fresh_preview,
            from_item=from_it,
            to_item=to_it,
            bookings_by_key=bookings_by_key,
            is_booked_detach=(
                has_booking_detach_intent or transport_req.inter_leg_booking_id is not None
            ),
            operation_id=operation_id,
            now=now,
            affected=affected,
        )

    if touched_wishlist_scopes:
        await _reconcile_wishlist_assignments(
            domain_uow,
            trip=trip,
            plan_id=plan.id,
            touched_scopes=touched_wishlist_scopes,
            backup_intent_scopes=backup_intent_scopes,
            operation_id=operation_id,
            now=now,
            affected=affected,
        )

    new_rev = plan.plan_revision + 1
    refreshed_plan = await domain_uow.itinerary.refresh_plan_projections_and_bump_revision(
        plan_id=plan.id,
        new_plan_revision=new_rev,
        new_plan_revision_id=_plan_revision_id(plan.id, new_rev),
        updated_at=now,
        updated_needs_review=(
            updated_needs_review if len(updated_needs_review) != len(plan.needs_review) else None
        ),
    )
    plan_ack = await _emit_change(
        domain_uow,
        scope_id=trip.scope_id,
        entity_type="trip_plan",
        entity_id=refreshed_plan.id,
        change_type=SyncChangeType.UPSERT,
        entity_version=refreshed_plan.plan_revision,
        operation_id=operation_id,
        payload_dto=refreshed_plan.to_sync_dto(),
        deleted_at=None,
        now=now,
    )
    affected.insert(0, plan_ack)

    await domain_uow.record_audit(
        principal=auth_principal,
        action=f"sync.command.{command_type.value}",
        target_type="trip_plan",
        target_id=str(refreshed_plan.id),
        before_version=plan.plan_revision,
        after_version=refreshed_plan.plan_revision,
        request_id=request_id,
        correlation_id=correlation_id,
        operation_id=operation_id,
        metadata={
            "entity_type": "trip_plan",
            "rule_set_version": execution_rule_set_version,
            "tzdb_version": tz_provider.tzdb_version,
            "affected_count": len(affected),
        },
    )
    return _build_b2_output(
        operation_id=operation_id,
        primary_entity_type="trip_plan",
        primary_entity_id=refreshed_plan.id,
        trip=trip,
        primary_version=refreshed_plan.plan_revision,
        primary_deleted_at=None,
        affected=affected,
        now=now,
        status_code=200,
        ctx=ctx,
    )


# ---------------------------------------------------------------------------
# Booking, Finance Anti-Double-Counting & Needs-Review Handlers (3)
# ---------------------------------------------------------------------------


async def _handle_booking_upsert(
    *,
    domain_uow: SyncUnitOfWork,
    auth_principal: Principal,
    account_id: UUID,
    entity_id: UUID,
    target_trip_id: UUID,
    base_version: int | None,
    canonical: Mapping[str, Any],
    operation_id: str,
    now: datetime,
    request_id: str | None,
    correlation_id: str | None,
    ctx: CommandExecutionContext,
    booking_ref_protector: BookingRefProtector,
    tz_provider: TzProvider,
) -> SyncIdempotentOutput:
    expected_plan_id = UUID(canonical["plan_id"]) if canonical.get("plan_id") else None
    trip, plan = await _lock_trip_and_plan(
        domain_uow, trip_id=target_trip_id, expected_plan_id=expected_plan_id
    )
    budget = await domain_uow.finance.get_budget_state_by_trip_id_for_update(trip_id=trip.id)
    exp_versions: Mapping[str, int] = canonical.get("expected_versions", {})
    _check_expected_plan_revision(
        expected_versions=exp_versions, trip=trip, plan=plan, budget=budget
    )
    if (
        "budget_version" in exp_versions
        and budget is not None
        and exp_versions["budget_version"] != budget.version
    ):
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="TripBudgetState version conflict; refresh and retry.",
            extensions={
                "conflict_entity_type": "trip_budget",
                "conflict_entity_id": str(budget.id),
                "server_version": budget.version,
                "server_bundle": _build_b2_server_bundle(trip=trip, plan=plan, budget=budget),
            },
        )

    is_create = base_version is None or base_version == 0
    existing = await domain_uow.itinerary.get_booking_for_update(booking_id=entity_id)
    if is_create:
        if existing is not None:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Booking identifier already exists.",
                extensions={
                    "conflict_entity_type": "booking",
                    "conflict_entity_id": str(existing.id),
                    "server_version": existing.version,
                    "server_snapshot": existing.to_sync_dto(),
                },
            )
        existing_key = await domain_uow.itinerary.get_active_booking_by_key(
            plan_id=plan.id, booking_key=canonical["booking_key"]
        )
        if existing_key is not None:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Active booking with this booking_key already exists.",
                extensions={
                    "conflict_entity_type": "booking",
                    "conflict_entity_id": str(existing_key.id),
                    "server_version": existing_key.version,
                    "server_snapshot": existing_key.to_sync_dto(),
                },
            )
    else:
        if existing is None or existing.trip_id != trip.id or existing.plan_id != plan.id:
            raise AppError(code=ErrorCode.NOT_FOUND, detail="Booking was not found.")
        if existing.deleted_at is not None or existing.version != base_version:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Booking version conflict; refresh and retry.",
                extensions={
                    "conflict_entity_type": "booking",
                    "conflict_entity_id": str(existing.id),
                    "server_version": existing.version,
                    "server_snapshot": existing.to_sync_dto(),
                    "server_bundle": _build_b2_server_bundle(trip=trip, plan=plan, budget=budget),
                },
            )

    target_kind = cast(BookingTargetKind, canonical["target_kind"])
    leg_key, day_trip_key, default_tz, target_day_trip = _validate_booking_target(
        plan=plan,
        target_kind=target_kind,
        target_id=canonical["target_id"],
        scheduled_day=canonical.get("scheduled_day"),
    )
    temporal = resolve_temporal_fields(
        time_basis=canonical["time_basis"],
        start_utc_raw=canonical.get("start_utc"),
        end_utc_raw=canonical.get("end_utc"),
        local_date_raw=canonical.get("local_date"),
        local_time_raw=canonical.get("local_time"),
        iana_timezone_raw=canonical.get("iana_timezone"),
        ambiguous_policy_raw=canonical.get("ambiguous_policy"),
        nonexistent_policy_raw=canonical.get("nonexistent_policy"),
        duration_minutes_raw=canonical.get("duration_minutes"),
        default_timezone=default_tz,
        tz_provider=tz_provider,
    )
    _validate_day_trip_return_window(
        plan=plan,
        day_trip=target_day_trip,
        leg_timezone=default_tz,
        trip=trip,
        temporal=temporal,
        tz_provider=tz_provider,
    )

    place_uuid: UUID | None = None
    if canonical.get("place_id") is not None:
        place_uuid, _ = await _resolve_place_reference(
            domain_uow, raw_place_ref=canonical["place_id"], field="body.payload.place_id"
        )

    # Protect confirmation_ref fail-closed (never store plaintext).
    conf_redacted: str | None
    conf_stored: str | None
    if canonical["confirmation_ref_provided"]:
        raw_conf = canonical["confirmation_ref"]
        if raw_conf is None:
            conf_redacted = None
            conf_stored = None
        else:
            protected_ref = booking_ref_protector.protect(
                raw_ref=raw_conf,
                owner_account_id=account_id,
                trip_id=trip.id,
                booking_id=entity_id,
            )
            conf_redacted = protected_ref.redacted
            conf_stored = protected_ref.encrypted_or_redacted
    elif existing is not None:
        conf_redacted = existing.confirmation_ref_redacted
        conf_stored = existing.confirmation_ref_encrypted_or_redacted
    else:
        conf_redacted = None
        conf_stored = None

    fcd_dt: datetime | None = None
    if canonical.get("free_cancellation_deadline_utc") is not None:
        fcd_dt, _ = parse_utc_instant_strict(
            canonical["free_cancellation_deadline_utc"],
            "body.payload.free_cancellation_deadline_utc",
        )

    # Validate & compute monetary conversion + BudgetBookingCommitment (AC-07.7).
    src_minor = (
        int(canonical["source_amount_minor"])
        if canonical.get("source_amount_minor") is not None
        else None
    )
    src_curr: str | None = canonical.get("source_currency")
    converted_minor: int | None = None
    trip_curr_val: str | None = None
    fx_snap: StoredFxRateSnapshot | None = None
    converted_money_obj = None

    if src_minor is not None and src_curr is not None:
        fx_snap = await _resolve_fx_snapshot_for_booking(
            domain_uow,
            trip=trip,
            account_id=account_id,
            source_currency=src_curr,
            fx_snapshot_id_str=canonical.get("fx_snapshot_id"),
            inline_fx=canonical.get("fx_snapshot"),
            now=now,
        )
        try:
            converted_money_obj = convert_money(
                Money(amount_minor=src_minor, currency=src_curr),
                fx_snap.to_domain(),
            )
        except MoneyDomainError as exc:
            raise b2_val_err(
                "body.payload.source_amount_minor",
                "value_error",
                exc.message,
                blocking_reasons=[exc.code],
            ) from exc
        converted_minor = converted_money_obj.converted.amount_minor
        trip_curr_val = trip.base_currency

    booking_key = existing.booking_key if existing is not None else canonical["booking_key"]
    leg_by_key = {lg.leg_key: lg for lg in plan.legs}
    country_code = leg_by_key[leg_key].country_code if leg_key in leg_by_key else None
    linked_est_key: str | None = canonical.get("linked_estimate_key")

    # Fail closed if a priced booking targets an inter-leg transit already included in main ticket.
    if target_kind == "TRANSIT" and src_minor is not None and src_minor > 0:
        target_transit = next(
            (t for t in plan.inter_leg_transits if t.transit_key == canonical["target_id"]),
            None,
        )
        if target_transit is not None and target_transit.included_in_main_ticket:
            raise b2_val_err(
                "body.payload.target_id",
                "value_error",
                (
                    f"Transit '{target_transit.transit_key}' is marked included_in_main_ticket "
                    "and cannot carry a separate priced booking."
                ),
                blocking_reasons=["BOOKING_LINKED_TO_INCLUDED_TRANSIT"],
            )

    # Pre-validate finance commitment BEFORE any DB write (fail-closed on included_in_main_ticket).
    updated_domain_budget = None
    if budget is not None and converted_money_obj is not None:
        domain_commit = BudgetBookingCommitment(
            booking_id=booking_key,
            amount=converted_money_obj,
            status="CONFIRMED",
            linked_estimate_id=linked_est_key,
            leg_id=leg_key,
            country_code=country_code,
        )
        try:
            updated_domain_budget = upsert_booking_commitment(
                budget.to_domain(),
                booking=domain_commit,
                recorded_at_utc=format_utc_iso(now),
            )
        except MoneyDomainError as exc:
            raise b2_val_err(
                "body.payload.linked_estimate_key",
                "value_error",
                exc.message,
                blocking_reasons=[exc.code],
            ) from exc

    # Enforce <= 1,000 schedule items cap BEFORE writing if creating a new linked HardBooking item.
    existing_items = await domain_uow.itinerary.list_schedule_items_for_plan(plan_id=plan.id)
    existing_linked_item: StoredScheduleItem | None = None
    for it in existing_items:
        if it.booking_id == entity_id or (
            existing is not None and it.booking_key == existing.booking_key
        ):
            existing_linked_item = it
            break

    sched_day_for_item = canonical.get("scheduled_day")
    if sched_day_for_item is None and target_day_trip is not None:
        sched_day_for_item = target_day_trip.scheduled_day
    if sched_day_for_item is None and leg_key is not None and leg_key in leg_by_key:
        sched_day_for_item = leg_by_key[leg_key].start_day
    should_sync_hard_item = (
        canonical["is_hard_booking"] and leg_key is not None and sched_day_for_item is not None
    )
    if (
        should_sync_hard_item
        and existing_linked_item is None
        and len(existing_items) >= MAX_SCHEDULE_ITEMS_PER_TRIP
    ):
        raise b2_val_err(
            "body.entity_id",
            "value_error",
            (
                f"Trip schedule already has {len(existing_items)} active items "
                f"(limit {MAX_SCHEDULE_ITEMS_PER_TRIP})."
            ),
            blocking_reasons=["SCHEDULE_ITEM_LIMIT_EXCEEDED"],
        )

    existing_bookings = await domain_uow.itinerary.list_bookings_for_plan(plan_id=plan.id)
    new_version = 1 if existing is None else existing.version + 1
    booking_record = StoredBooking(
        id=entity_id,
        plan_id=plan.id,
        trip_id=trip.id,
        scope_id=trip.scope_id,
        owner_account_id=account_id,
        booking_key=booking_key,
        sort_order=existing.sort_order if existing is not None else len(existing_bookings),
        title=canonical["title"],
        is_hard_booking=canonical["is_hard_booking"],
        target_kind=target_kind,
        target_id=canonical["target_id"],
        scheduled_day=canonical.get("scheduled_day"),
        status="ACTIVE",
        time_basis=temporal.time_basis,
        start_utc=temporal.start_utc,
        end_utc=temporal.end_utc,
        local_date=temporal.local_date,
        local_time=temporal.local_time,
        iana_timezone=temporal.iana_timezone,
        offset_seconds=temporal.offset_seconds,
        fold=temporal.fold,
        ambiguous_policy=temporal.ambiguous_policy,
        nonexistent_policy=temporal.nonexistent_policy,
        tzdb_version=temporal.tzdb_version,
        duration_minutes=temporal.duration_minutes,
        check_in_buffer_minutes=canonical["check_in_buffer_minutes"],
        provider_name=canonical["provider_name"],
        confirmation_ref_redacted=conf_redacted,
        confirmation_ref_encrypted_or_redacted=conf_stored,
        source_amount_minor=src_minor,
        source_currency=src_curr,
        converted_trip_minor=converted_minor,
        trip_currency=trip_curr_val,
        fx_snapshot_id=fx_snap.id if fx_snap is not None else None,
        linked_estimate_key=linked_est_key,
        free_cancellation_deadline_utc=fcd_dt,
        place_id=place_uuid,
        notes=canonical["notes"],
        version=new_version,
        deleted_at=None,
        created_at=existing.created_at if existing is not None else now,
        updated_at=now,
    )
    try:
        persisted_bk = (
            await domain_uow.itinerary.create_booking(booking_record)
            if existing is None
            else await domain_uow.itinerary.update_booking(booking_record)
        )
    except DuplicateBookingIdentifierError as exc:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Booking identifier or booking_key already exists.",
        ) from exc

    affected: list[AffectedEntityAck] = [
        await _emit_change(
            domain_uow,
            scope_id=trip.scope_id,
            entity_type="booking",
            entity_id=persisted_bk.id,
            change_type=SyncChangeType.UPSERT,
            entity_version=persisted_bk.version,
            operation_id=operation_id,
            payload_dto=persisted_bk.to_sync_dto(),
            deleted_at=None,
            now=now,
        )
    ]

    # Sync linked HARD_BOOKING schedule item atomically.
    if should_sync_hard_item:
        if existing_linked_item is not None:
            updated_linked = replace(
                existing_linked_item,
                leg_key=leg_key,
                day_trip_key=day_trip_key,
                title=persisted_bk.title,
                fixity="HARD_BOOKING",
                plan_status="SCHEDULED",
                day_index=sched_day_for_item,
                start_minute=temporal.start_minute,
                end_minute=temporal.end_minute,
                time_basis=temporal.time_basis,
                start_utc=temporal.start_utc,
                end_utc=temporal.end_utc,
                local_date=temporal.local_date,
                local_time=temporal.local_time,
                iana_timezone=temporal.iana_timezone,
                offset_seconds=temporal.offset_seconds,
                fold=temporal.fold,
                ambiguous_policy=temporal.ambiguous_policy,
                nonexistent_policy=temporal.nonexistent_policy,
                tzdb_version=temporal.tzdb_version,
                duration_minutes=temporal.duration_minutes,
                booking_id=persisted_bk.id,
                booking_key=persisted_bk.booking_key,
                place_id=persisted_bk.place_id,
                version=existing_linked_item.version + 1,
                updated_at=now,
            )
            persisted_linked = await domain_uow.itinerary.update_schedule_item(updated_linked)
        else:
            hb_item_key = f"hb:{persisted_bk.booking_key}"
            hb_item_id = deterministic_schedule_item_uuid(plan.id, hb_item_key)
            new_linked = StoredScheduleItem(
                id=hb_item_id,
                plan_id=plan.id,
                trip_id=trip.id,
                scope_id=trip.scope_id,
                owner_account_id=account_id,
                item_key=hb_item_key,
                sort_order=len(existing_items),
                leg_key=leg_key,
                day_trip_key=day_trip_key,
                title=persisted_bk.title,
                kind="SINGLE_PLACE" if persisted_bk.place_id is not None else "FREE_REST",
                fixity="HARD_BOOKING",
                plan_status="SCHEDULED",
                execution_status="PLANNED",
                day_index=sched_day_for_item,
                start_minute=temporal.start_minute,
                end_minute=temporal.end_minute,
                time_basis=temporal.time_basis,
                start_utc=temporal.start_utc,
                end_utc=temporal.end_utc,
                local_date=temporal.local_date,
                local_time=temporal.local_time,
                iana_timezone=temporal.iana_timezone,
                offset_seconds=temporal.offset_seconds,
                fold=temporal.fold,
                ambiguous_policy=temporal.ambiguous_policy,
                nonexistent_policy=temporal.nonexistent_policy,
                tzdb_version=temporal.tzdb_version,
                duration_minutes=temporal.duration_minutes,
                booking_id=persisted_bk.id,
                booking_key=persisted_bk.booking_key,
                place_id=persisted_bk.place_id,
                legacy_place_key=None,
                child_place_ids=(),
                participants=("owner",),
                meals_included=(),
                is_meal=False,
                is_must_go=False,
                indoor_suitable=None,
                dismissed_warnings=(),
                segment_transport=None,
                notes=persisted_bk.notes,
                version=1,
                deleted_at=None,
                created_at=now,
                updated_at=now,
            )
            persisted_linked = await domain_uow.itinerary.create_schedule_item(new_linked)
        affected.append(
            await _emit_change(
                domain_uow,
                scope_id=trip.scope_id,
                entity_type="schedule_item",
                entity_id=persisted_linked.id,
                change_type=SyncChangeType.UPSERT,
                entity_version=persisted_linked.version,
                operation_id=operation_id,
                payload_dto=persisted_linked.to_sync_dto(),
                deleted_at=None,
                now=now,
            )
        )
        bk_wl_scopes: set[tuple[UUID, str]] = set()
        if (
            existing_linked_item is not None
            and existing_linked_item.place_id is not None
            and existing_linked_item.leg_key is not None
        ):
            bk_wl_scopes.add((existing_linked_item.place_id, existing_linked_item.leg_key))
        if persisted_linked.place_id is not None and persisted_linked.leg_key is not None:
            bk_wl_scopes.add((persisted_linked.place_id, persisted_linked.leg_key))
        if bk_wl_scopes:
            await _reconcile_wishlist_assignments(
                domain_uow,
                trip=trip,
                plan_id=plan.id,
                touched_scopes=bk_wl_scopes,
                backup_intent_scopes=set(),
                operation_id=operation_id,
                now=now,
                affected=affected,
            )

    # Persist BudgetBookingCommitment + append-only ForecastRevisionSnapshot.
    if (
        budget is not None
        and updated_domain_budget is not None
        and fx_snap is not None
        and src_minor is not None
        and src_curr is not None
        and converted_minor is not None
    ):
        existing_c = next(
            (c for c in budget.booking_commitments if c.booking_id == persisted_bk.id),
            None,
        )
        stored_commit = StoredBudgetBookingCommitment(
            id=existing_c.id if existing_c is not None else uuid4(),
            budget_state_id=budget.id,
            booking_id=persisted_bk.id,
            trip_id=trip.id,
            scope_id=trip.scope_id,
            owner_account_id=account_id,
            booking_key=persisted_bk.booking_key,
            status="CONFIRMED",
            source_amount_minor=src_minor,
            source_currency=src_curr,
            converted_trip_minor=converted_minor,
            trip_currency=trip.base_currency,
            currency_registry_version=fx_snap.currency_registry_version,
            fx_snapshot_id=fx_snap.id,
            fx_snapshot=fx_snap,
            linked_estimate_key=linked_est_key,
            leg_key=leg_key,
            country_code=country_code,
            created_at=existing_c.created_at if existing_c is not None else now,
            updated_at=now,
        )
        persisted_commit = await domain_uow.finance.upsert_booking_commitment(stored_commit)
        latest_rev = updated_domain_budget.forecast_history[-1]
        stored_rev = StoredForecastRevisionSnapshot(
            id=uuid4(),
            budget_state_id=budget.id,
            trip_id=trip.id,
            scope_id=trip.scope_id,
            owner_account_id=account_id,
            revision=latest_rev.revision,
            recorded_at_utc=now,
            reason=latest_rev.reason,
            forecast_total_minor=latest_rev.forecast_total_minor,
            unbooked_estimates_minor=latest_rev.unbooked_estimates_minor,
            confirmed_bookings_minor=latest_rev.confirmed_bookings_minor,
            created_at=now,
        )
        await domain_uow.finance.append_forecast_revision(stored_rev)
        new_commitments = (
            tuple(
                persisted_commit if c.booking_id == persisted_bk.id else c
                for c in budget.booking_commitments
            )
            if existing_c is not None
            else (*budget.booking_commitments, persisted_commit)
        )
        updated_budget = replace(
            budget,
            forecast_revision=updated_domain_budget.forecast_revision,
            version=budget.version + 1,
            updated_at=now,
            forecast_history=(*budget.forecast_history, stored_rev),
            booking_commitments=new_commitments,
        )
        persisted_budget = await domain_uow.finance.update_budget_state(updated_budget)
        affected.append(
            await _emit_change(
                domain_uow,
                scope_id=trip.scope_id,
                entity_type="trip_budget",
                entity_id=persisted_budget.id,
                change_type=SyncChangeType.UPSERT,
                entity_version=persisted_budget.version,
                operation_id=operation_id,
                payload_dto=persisted_budget.to_sync_dto(),
                deleted_at=None,
                now=now,
            )
        )

    new_rev = plan.plan_revision + 1
    refreshed_plan = await domain_uow.itinerary.refresh_plan_projections_and_bump_revision(
        plan_id=plan.id,
        new_plan_revision=new_rev,
        new_plan_revision_id=_plan_revision_id(plan.id, new_rev),
        updated_at=now,
    )
    affected.append(
        await _emit_change(
            domain_uow,
            scope_id=trip.scope_id,
            entity_type="trip_plan",
            entity_id=refreshed_plan.id,
            change_type=SyncChangeType.UPSERT,
            entity_version=refreshed_plan.plan_revision,
            operation_id=operation_id,
            payload_dto=refreshed_plan.to_sync_dto(),
            deleted_at=None,
            now=now,
        )
    )

    await _enqueue_booking_outbox_intents(
        domain_uow, account_id=account_id, booking=persisted_bk, now=now
    )
    await domain_uow.record_audit(
        principal=auth_principal,
        action="sync.command.booking.upsert",
        target_type="booking",
        target_id=str(persisted_bk.id),
        before_version=existing.version if existing is not None else None,
        after_version=persisted_bk.version,
        request_id=request_id,
        correlation_id=correlation_id,
        operation_id=operation_id,
        metadata={
            "entity_type": "booking",
            "plan_revision": refreshed_plan.plan_revision,
            "affected_count": len(affected),
        },
    )
    return _build_b2_output(
        operation_id=operation_id,
        primary_entity_type="booking",
        primary_entity_id=persisted_bk.id,
        trip=trip,
        primary_version=persisted_bk.version,
        primary_deleted_at=None,
        affected=affected,
        now=now,
        status_code=201 if is_create else 200,
        ctx=ctx,
    )


async def _handle_booking_cancel(
    *,
    domain_uow: SyncUnitOfWork,
    auth_principal: Principal,
    account_id: UUID,
    entity_id: UUID,
    target_trip_id: UUID,
    base_version: int,
    canonical: Mapping[str, Any],
    operation_id: str,
    now: datetime,
    request_id: str | None,
    correlation_id: str | None,
    ctx: CommandExecutionContext,
) -> SyncIdempotentOutput:
    trip, plan = await _lock_trip_and_plan(domain_uow, trip_id=target_trip_id)
    exp_versions: Mapping[str, int] = canonical.get("expected_versions", {})
    _check_expected_plan_revision(expected_versions=exp_versions, trip=trip, plan=plan)

    existing = await domain_uow.itinerary.get_booking_for_update(booking_id=entity_id)
    if existing is None or existing.trip_id != trip.id or existing.plan_id != plan.id:
        raise AppError(code=ErrorCode.NOT_FOUND, detail="Booking was not found.")
    if existing.deleted_at is not None or existing.version != base_version:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Booking version conflict; refresh and retry.",
            extensions={
                "conflict_entity_type": "booking",
                "conflict_entity_id": str(existing.id),
                "server_version": existing.version,
                "server_snapshot": existing.to_sync_dto(),
                "server_bundle": _build_b2_server_bundle(trip=trip, plan=plan),
            },
        )
    if existing.status == "CANCELLED":
        raise b2_val_err(
            "body.entity_id",
            "value_error",
            "Booking is already cancelled.",
            blocking_reasons=["BOOKING_ALREADY_CANCELLED"],
        )

    cancelled_bk = replace(
        existing,
        status="CANCELLED",
        version=existing.version + 1,
        updated_at=now,
    )
    persisted_bk = await domain_uow.itinerary.update_booking(cancelled_bk)

    affected: list[AffectedEntityAck] = [
        await _emit_change(
            domain_uow,
            scope_id=trip.scope_id,
            entity_type="booking",
            entity_id=persisted_bk.id,
            change_type=SyncChangeType.UPSERT,
            entity_version=persisted_bk.version,
            operation_id=operation_id,
            payload_dto=persisted_bk.to_sync_dto(),
            deleted_at=None,
            now=now,
        )
    ]

    # Update or tombstone linked schedule items.
    active_items = await domain_uow.itinerary.list_schedule_items_for_plan(plan_id=plan.id)
    remove_linked = bool(canonical.get("remove_linked_schedule_items", True))
    cancel_wl_scopes: set[tuple[UUID, str]] = set()
    for it in active_items:
        if it.booking_id != persisted_bk.id and it.booking_key != persisted_bk.booking_key:
            continue
        if it.place_id is not None and it.leg_key is not None:
            cancel_wl_scopes.add((it.place_id, it.leg_key))
        if remove_linked:
            tomb_item = replace(it, deleted_at=now, version=it.version + 1, updated_at=now)
            saved_it = await domain_uow.itinerary.update_schedule_item(tomb_item)
            affected.append(
                await _emit_change(
                    domain_uow,
                    scope_id=trip.scope_id,
                    entity_type="schedule_item",
                    entity_id=saved_it.id,
                    change_type=SyncChangeType.TOMBSTONE,
                    entity_version=saved_it.version,
                    operation_id=operation_id,
                    payload_dto=saved_it.to_tombstone_dto(),
                    deleted_at=saved_it.deleted_at,
                    now=now,
                )
            )
        else:
            unlinked = replace(
                it,
                fixity="FLEXIBLE",
                plan_status="UNSCHEDULED",
                execution_status="SKIPPED",
                booking_id=None,
                booking_key=None,
                version=it.version + 1,
                updated_at=now,
            )
            saved_it = await domain_uow.itinerary.update_schedule_item(unlinked)
            affected.append(
                await _emit_change(
                    domain_uow,
                    scope_id=trip.scope_id,
                    entity_type="schedule_item",
                    entity_id=saved_it.id,
                    change_type=SyncChangeType.UPSERT,
                    entity_version=saved_it.version,
                    operation_id=operation_id,
                    payload_dto=saved_it.to_sync_dto(),
                    deleted_at=None,
                    now=now,
                )
            )

    if cancel_wl_scopes:
        await _reconcile_wishlist_assignments(
            domain_uow,
            trip=trip,
            plan_id=plan.id,
            touched_scopes=cancel_wl_scopes,
            backup_intent_scopes=set(),
            operation_id=operation_id,
            now=now,
            affected=affected,
        )

    # Restore estimate fallback in CurrentForecast if a commitment exists.
    await _cancel_booking_budget_commitment_if_present(
        domain_uow,
        trip=trip,
        plan=plan,
        booking=persisted_bk,
        expected_versions=exp_versions,
        operation_id=operation_id,
        now=now,
        affected=affected,
    )

    # Resolve any open NeedsReview entries pointing to this booking.
    resolved_nr = [
        (
            replace(nr, resolution_status="RESOLVED", resolved_at=now)
            if nr.source_id == persisted_bk.booking_key and nr.resolution_status == "OPEN"
            else nr
        )
        for nr in plan.needs_review
    ]
    nr_changed = any(a != b for a, b in zip(plan.needs_review, resolved_nr, strict=True))

    new_rev = plan.plan_revision + 1
    refreshed_plan = await domain_uow.itinerary.refresh_plan_projections_and_bump_revision(
        plan_id=plan.id,
        new_plan_revision=new_rev,
        new_plan_revision_id=_plan_revision_id(plan.id, new_rev),
        updated_at=now,
        updated_needs_review=resolved_nr if nr_changed else None,
    )
    affected.append(
        await _emit_change(
            domain_uow,
            scope_id=trip.scope_id,
            entity_type="trip_plan",
            entity_id=refreshed_plan.id,
            change_type=SyncChangeType.UPSERT,
            entity_version=refreshed_plan.plan_revision,
            operation_id=operation_id,
            payload_dto=refreshed_plan.to_sync_dto(),
            deleted_at=None,
            now=now,
        )
    )

    await _enqueue_booking_outbox_intents(
        domain_uow, account_id=account_id, booking=persisted_bk, now=now
    )
    await domain_uow.record_audit(
        principal=auth_principal,
        action="sync.command.booking.cancel",
        target_type="booking",
        target_id=str(persisted_bk.id),
        before_version=existing.version,
        after_version=persisted_bk.version,
        request_id=request_id,
        correlation_id=correlation_id,
        operation_id=operation_id,
        metadata={
            "entity_type": "booking",
            "plan_revision": refreshed_plan.plan_revision,
            "affected_count": len(affected),
        },
    )
    return _build_b2_output(
        operation_id=operation_id,
        primary_entity_type="booking",
        primary_entity_id=persisted_bk.id,
        trip=trip,
        primary_version=persisted_bk.version,
        primary_deleted_at=None,
        affected=affected,
        now=now,
        status_code=200,
        ctx=ctx,
    )


async def _handle_needs_review_resolve(
    *,
    domain_uow: SyncUnitOfWork,
    auth_principal: Principal,
    account_id: UUID,
    plan_id: UUID,
    target_trip_id: UUID,
    base_version: int,
    canonical: Mapping[str, Any],
    operation_id: str,
    now: datetime,
    request_id: str | None,
    correlation_id: str | None,
    ctx: CommandExecutionContext,
    tz_provider: TzProvider,
) -> SyncIdempotentOutput:
    trip, plan = await _lock_trip_and_plan(
        domain_uow, trip_id=target_trip_id, expected_plan_id=plan_id
    )
    if plan.plan_revision != base_version:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="TripPlan revision conflict; refresh and retry.",
            extensions={
                "conflict_entity_type": "trip_plan",
                "conflict_entity_id": str(plan.id),
                "server_version": plan.plan_revision,
                "current_plan_revision": plan.plan_revision,
                "server_bundle": _build_b2_server_bundle(trip=trip, plan=plan),
            },
        )

    entry_key = canonical["entry_key"]
    target_entry = next(
        (
            nr
            for nr in plan.needs_review
            if nr.entry_key == entry_key and nr.resolution_status == "OPEN"
        ),
        None,
    )
    if target_entry is None:
        raise b2_val_err(
            "body.payload.entry_key",
            "value_error",
            f"Open NeedsReview entry '{entry_key}' was not found.",
            blocking_reasons=["NEEDS_REVIEW_ENTRY_NOT_FOUND"],
        )

    action: str = canonical["resolution_action"]
    exp_versions: Mapping[str, int] = canonical.get("expected_versions", {})
    affected: list[AffectedEntityAck] = []

    target_booking = await domain_uow.itinerary.get_active_booking_by_key(
        plan_id=plan.id, booking_key=target_entry.source_id
    )
    if (
        target_booking is not None
        and "booking_version" in exp_versions
        and exp_versions["booking_version"] != target_booking.version
    ):
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Referenced booking version conflict; refresh and retry.",
            extensions={
                "conflict_entity_type": "booking",
                "conflict_entity_id": str(target_booking.id),
                "server_version": target_booking.version,
                "server_snapshot": target_booking.to_sync_dto(),
                "server_bundle": _build_b2_server_bundle(trip=trip, plan=plan),
            },
        )

    active_items = await domain_uow.itinerary.list_schedule_items_for_plan(plan_id=plan.id)

    nr_wl_scopes: set[tuple[UUID, str]] = set()
    if action in {"REATTACH", "EDIT"}:
        if target_booking is not None:
            bu: Mapping[str, Any] = canonical.get("booking_updates", {})
            new_tk = cast(
                BookingTargetKind,
                bu.get("target_kind") or canonical.get("target_kind") or target_booking.target_kind,
            )
            new_tid = str(
                bu.get("target_id") or canonical.get("target_id") or target_booking.target_id
            )
            new_day = (
                bu["scheduled_day"]
                if "scheduled_day" in bu
                else (
                    canonical["scheduled_day"]
                    if canonical.get("scheduled_day") is not None
                    else target_booking.scheduled_day
                )
            )
            leg_key, dt_key, default_tz, resolved_dt = _validate_booking_target(
                plan=plan,
                target_kind=new_tk,
                target_id=new_tid,
                scheduled_day=new_day,
                error_code="HARD_BOOKING_REATTACH_INVALID",
            )
            if new_day is None and resolved_dt is not None:
                new_day = resolved_dt.scheduled_day
            t_updates: dict[str, Any] = {}
            res_t: ResolvedTemporalFields | None = None
            if any(
                k in bu
                for k in (
                    "time_basis",
                    "start_utc",
                    "end_utc",
                    "local_date",
                    "local_time",
                    "iana_timezone",
                    "ambiguous_policy",
                    "nonexistent_policy",
                    "duration_minutes",
                )
            ):
                tb = bu.get("time_basis", target_booking.time_basis)
                res_t = resolve_temporal_fields(
                    time_basis=tb,
                    start_utc_raw=bu.get(
                        "start_utc",
                        format_utc_iso(target_booking.start_utc)
                        if target_booking.start_utc is not None and tb == "FIXED_INSTANT"
                        else None,
                    ),
                    end_utc_raw=bu.get(
                        "end_utc",
                        format_utc_iso(target_booking.end_utc)
                        if target_booking.end_utc is not None and tb == "FIXED_INSTANT"
                        else None,
                    ),
                    local_date_raw=bu.get(
                        "local_date",
                        target_booking.local_date.isoformat()
                        if target_booking.local_date is not None and tb == "FIXED_LOCAL"
                        else None,
                    ),
                    local_time_raw=bu.get(
                        "local_time",
                        target_booking.local_time.strftime("%H:%M:%S")
                        if target_booking.local_time is not None and tb != "FIXED_INSTANT"
                        else None,
                    ),
                    iana_timezone_raw=bu.get("iana_timezone", target_booking.iana_timezone),
                    ambiguous_policy_raw=bu.get(
                        "ambiguous_policy", target_booking.ambiguous_policy
                    ),
                    nonexistent_policy_raw=bu.get(
                        "nonexistent_policy", target_booking.nonexistent_policy
                    ),
                    duration_minutes_raw=bu.get(
                        "duration_minutes", target_booking.duration_minutes
                    ),
                    default_timezone=default_tz,
                    field_prefix="body.payload.booking_updates",
                    tz_provider=tz_provider,
                )
                t_updates = {
                    "time_basis": res_t.time_basis,
                    "start_utc": res_t.start_utc,
                    "end_utc": res_t.end_utc,
                    "local_date": res_t.local_date,
                    "local_time": res_t.local_time,
                    "iana_timezone": res_t.iana_timezone,
                    "offset_seconds": res_t.offset_seconds,
                    "fold": res_t.fold,
                    "ambiguous_policy": res_t.ambiguous_policy,
                    "nonexistent_policy": res_t.nonexistent_policy,
                    "tzdb_version": res_t.tzdb_version,
                    "duration_minutes": res_t.duration_minutes,
                }
            _validate_day_trip_return_window(
                plan=plan,
                day_trip=resolved_dt,
                leg_timezone=default_tz,
                trip=trip,
                temporal=res_t,
                booking=target_booking if res_t is None else None,
                error_code="HARD_BOOKING_REATTACH_INVALID",
                tz_provider=tz_provider,
            )

            updated_bk = replace(
                target_booking,
                title=bu.get("title", target_booking.title),
                notes=bu.get("notes", target_booking.notes),
                target_kind=new_tk,
                target_id=new_tid,
                scheduled_day=new_day,
                status="ACTIVE",
                version=target_booking.version + 1,
                updated_at=now,
                **t_updates,
            )
            persisted_bk = await domain_uow.itinerary.update_booking(updated_bk)
            affected.append(
                await _emit_change(
                    domain_uow,
                    scope_id=trip.scope_id,
                    entity_type="booking",
                    entity_id=persisted_bk.id,
                    change_type=SyncChangeType.UPSERT,
                    entity_version=persisted_bk.version,
                    operation_id=operation_id,
                    payload_dto=persisted_bk.to_sync_dto(),
                    deleted_at=None,
                    now=now,
                )
            )
            await _enqueue_booking_outbox_intents(
                domain_uow, account_id=account_id, booking=persisted_bk, now=now
            )
            for it in active_items:
                if it.booking_id == persisted_bk.id or it.booking_key == persisted_bk.booking_key:
                    if it.place_id is not None and it.leg_key is not None:
                        nr_wl_scopes.add((it.place_id, it.leg_key))
                    reattached_item = replace(
                        it,
                        leg_key=leg_key,
                        day_trip_key=dt_key,
                        day_index=new_day if new_day is not None else it.day_index,
                        title=persisted_bk.title,
                        plan_status="SCHEDULED",
                        version=it.version + 1,
                        updated_at=now,
                    )
                    saved_it = await domain_uow.itinerary.update_schedule_item(reattached_item)
                    if saved_it.place_id is not None and saved_it.leg_key is not None:
                        nr_wl_scopes.add((saved_it.place_id, saved_it.leg_key))
                    affected.append(
                        await _emit_change(
                            domain_uow,
                            scope_id=trip.scope_id,
                            entity_type="schedule_item",
                            entity_id=saved_it.id,
                            change_type=SyncChangeType.UPSERT,
                            entity_version=saved_it.version,
                            operation_id=operation_id,
                            payload_dto=saved_it.to_sync_dto(),
                            deleted_at=None,
                            now=now,
                        )
                    )
        else:
            # SCHEDULE_ITEM needs-review entry resolution
            target_item = next(
                (it for it in active_items if it.item_key == target_entry.source_id), None
            )
            if target_item is not None:
                bu = canonical.get("booking_updates", {})
                new_leg = str(canonical.get("target_id") or target_item.leg_key or "")
                new_day_idx = (
                    canonical["scheduled_day"]
                    if canonical.get("scheduled_day") is not None
                    else target_item.day_index
                )
                if new_leg and new_day_idx is not None:
                    nr_leg_tz, nr_dt = _validate_leg_day_and_day_trip(
                        plan=plan,
                        leg_key=new_leg,
                        day_index=new_day_idx,
                        day_trip_key=target_item.day_trip_key,
                    )
                    _validate_day_trip_return_window(
                        plan=plan,
                        day_trip=nr_dt,
                        leg_timezone=nr_leg_tz,
                        trip=trip,
                        item=target_item,
                        tz_provider=tz_provider,
                    )
                if target_item.place_id is not None and target_item.leg_key is not None:
                    nr_wl_scopes.add((target_item.place_id, target_item.leg_key))
                resolved_it = replace(
                    target_item,
                    title=bu.get("title", target_item.title),
                    notes=bu.get("notes", target_item.notes),
                    leg_key=new_leg or target_item.leg_key,
                    day_index=new_day_idx,
                    plan_status="SCHEDULED",
                    version=target_item.version + 1,
                    updated_at=now,
                )
                saved_it = await domain_uow.itinerary.update_schedule_item(resolved_it)
                if saved_it.place_id is not None and saved_it.leg_key is not None:
                    nr_wl_scopes.add((saved_it.place_id, saved_it.leg_key))
                affected.append(
                    await _emit_change(
                        domain_uow,
                        scope_id=trip.scope_id,
                        entity_type="schedule_item",
                        entity_id=saved_it.id,
                        change_type=SyncChangeType.UPSERT,
                        entity_version=saved_it.version,
                        operation_id=operation_id,
                        payload_dto=saved_it.to_sync_dto(),
                        deleted_at=None,
                        now=now,
                    )
                )
    else:
        # MARK_CANCELLED
        if target_booking is not None:
            cancelled_bk = replace(
                target_booking,
                status="CANCELLED",
                version=target_booking.version + 1,
                updated_at=now,
            )
            persisted_bk = await domain_uow.itinerary.update_booking(cancelled_bk)
            affected.append(
                await _emit_change(
                    domain_uow,
                    scope_id=trip.scope_id,
                    entity_type="booking",
                    entity_id=persisted_bk.id,
                    change_type=SyncChangeType.UPSERT,
                    entity_version=persisted_bk.version,
                    operation_id=operation_id,
                    payload_dto=persisted_bk.to_sync_dto(),
                    deleted_at=None,
                    now=now,
                )
            )
            for it in active_items:
                if it.booking_id == persisted_bk.id or it.booking_key == persisted_bk.booking_key:
                    if it.place_id is not None and it.leg_key is not None:
                        nr_wl_scopes.add((it.place_id, it.leg_key))
                    tomb_it = replace(it, deleted_at=now, version=it.version + 1, updated_at=now)
                    saved_it = await domain_uow.itinerary.update_schedule_item(tomb_it)
                    affected.append(
                        await _emit_change(
                            domain_uow,
                            scope_id=trip.scope_id,
                            entity_type="schedule_item",
                            entity_id=saved_it.id,
                            change_type=SyncChangeType.TOMBSTONE,
                            entity_version=saved_it.version,
                            operation_id=operation_id,
                            payload_dto=saved_it.to_tombstone_dto(),
                            deleted_at=saved_it.deleted_at,
                            now=now,
                        )
                    )
            await _cancel_booking_budget_commitment_if_present(
                domain_uow,
                trip=trip,
                plan=plan,
                booking=persisted_bk,
                expected_versions=exp_versions,
                operation_id=operation_id,
                now=now,
                affected=affected,
            )
            await _enqueue_booking_outbox_intents(
                domain_uow, account_id=account_id, booking=persisted_bk, now=now
            )
        else:
            target_item = next(
                (it for it in active_items if it.item_key == target_entry.source_id), None
            )
            if target_item is not None:
                if target_item.place_id is not None and target_item.leg_key is not None:
                    nr_wl_scopes.add((target_item.place_id, target_item.leg_key))
                skipped_it = replace(
                    target_item,
                    plan_status="UNSCHEDULED",
                    execution_status="SKIPPED",
                    version=target_item.version + 1,
                    updated_at=now,
                )
                saved_it = await domain_uow.itinerary.update_schedule_item(skipped_it)
                affected.append(
                    await _emit_change(
                        domain_uow,
                        scope_id=trip.scope_id,
                        entity_type="schedule_item",
                        entity_id=saved_it.id,
                        change_type=SyncChangeType.UPSERT,
                        entity_version=saved_it.version,
                        operation_id=operation_id,
                        payload_dto=saved_it.to_sync_dto(),
                        deleted_at=None,
                        now=now,
                    )
                )

    if nr_wl_scopes:
        await _reconcile_wishlist_assignments(
            domain_uow,
            trip=trip,
            plan_id=plan.id,
            touched_scopes=nr_wl_scopes,
            backup_intent_scopes=set(),
            operation_id=operation_id,
            now=now,
            affected=affected,
        )

    updated_nr = [
        (
            replace(nr, resolution_status="RESOLVED", resolved_at=now)
            if nr.entry_key == entry_key
            else nr
        )
        for nr in plan.needs_review
    ]
    new_rev = plan.plan_revision + 1
    refreshed_plan = await domain_uow.itinerary.refresh_plan_projections_and_bump_revision(
        plan_id=plan.id,
        new_plan_revision=new_rev,
        new_plan_revision_id=_plan_revision_id(plan.id, new_rev),
        updated_at=now,
        updated_needs_review=updated_nr,
    )
    # Fail closed if resulting TripPlan violates any structural invariant.
    trip_state = cast(TripState, cast(Literal["PLANNING", "ACTIVE"], trip.status.value))
    try:
        assert_plan_invariants(refreshed_plan.to_domain(trip_state=trip_state))
    except RouteInvariantError as exc:
        raise b2_val_err(
            "body.payload",
            "value_error",
            exc.message,
            blocking_reasons=["HARD_BOOKING_REATTACH_INVALID", exc.code],
        ) from exc

    plan_ack = await _emit_change(
        domain_uow,
        scope_id=trip.scope_id,
        entity_type="trip_plan",
        entity_id=refreshed_plan.id,
        change_type=SyncChangeType.UPSERT,
        entity_version=refreshed_plan.plan_revision,
        operation_id=operation_id,
        payload_dto=refreshed_plan.to_sync_dto(),
        deleted_at=None,
        now=now,
    )
    affected.insert(0, plan_ack)

    await domain_uow.record_audit(
        principal=auth_principal,
        action="sync.command.needs_review.resolve",
        target_type="trip_plan",
        target_id=str(refreshed_plan.id),
        before_version=plan.plan_revision,
        after_version=refreshed_plan.plan_revision,
        request_id=request_id,
        correlation_id=correlation_id,
        operation_id=operation_id,
        metadata={
            "entity_type": "trip_plan",
            "resolution_action": action,
            "affected_count": len(affected),
        },
    )
    return _build_b2_output(
        operation_id=operation_id,
        primary_entity_type="trip_plan",
        primary_entity_id=refreshed_plan.id,
        trip=trip,
        primary_version=refreshed_plan.plan_revision,
        primary_deleted_at=None,
        affected=affected,
        now=now,
        status_code=200,
        ctx=ctx,
    )


# ---------------------------------------------------------------------------
# Lodging Handlers (2)
# ---------------------------------------------------------------------------


async def _handle_lodging_upsert(
    *,
    domain_uow: SyncUnitOfWork,
    auth_principal: Principal,
    account_id: UUID,
    entity_id: UUID,
    target_trip_id: UUID,
    base_version: int | None,
    canonical: Mapping[str, Any],
    operation_id: str,
    now: datetime,
    request_id: str | None,
    correlation_id: str | None,
    ctx: CommandExecutionContext,
) -> SyncIdempotentOutput:
    expected_plan_id = UUID(canonical["plan_id"]) if canonical.get("plan_id") else None
    trip, plan = await _lock_trip_and_plan(
        domain_uow, trip_id=target_trip_id, expected_plan_id=expected_plan_id
    )
    if canonical["leg_key"] not in {lg.leg_key for lg in plan.legs}:
        raise b2_val_err(
            "body.payload.leg_key",
            "value_error",
            f"Unknown leg_key '{canonical['leg_key']}' in TripPlan.",
            blocking_reasons=["CROSS_SCOPE_REFERENCE"],
        )

    booking_uuid: UUID | None = None
    if canonical.get("booking_id") is not None:
        booking_uuid = UUID(canonical["booking_id"])
        bk = await domain_uow.itinerary.get_booking_by_id(booking_id=booking_uuid)
        if bk is None or bk.deleted_at is not None or bk.plan_id != plan.id:
            raise b2_val_err(
                "body.payload.booking_id",
                "value_error",
                "Referenced booking was not found in this TripPlan.",
                blocking_reasons=["CROSS_SCOPE_REFERENCE"],
            )

    is_create = base_version is None or base_version == 0
    existing = await domain_uow.itinerary.get_lodging_for_update(lodging_id=entity_id)
    if is_create:
        if existing is not None:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Lodging identifier already exists.",
                extensions={
                    "conflict_entity_type": "trip_lodging",
                    "conflict_entity_id": str(existing.id),
                    "server_version": existing.version,
                    "server_snapshot": existing.to_sync_dto(),
                },
            )
    else:
        if existing is None or existing.trip_id != trip.id or existing.plan_id != plan.id:
            raise AppError(code=ErrorCode.NOT_FOUND, detail="Lodging was not found.")
        if existing.deleted_at is not None or existing.version != base_version:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Lodging version conflict; refresh and retry.",
                extensions={
                    "conflict_entity_type": "trip_lodging",
                    "conflict_entity_id": str(existing.id),
                    "server_version": existing.version,
                    "server_snapshot": existing.to_sync_dto(),
                },
            )

    ci_time: time | None = (
        parse_local_time_strict(canonical["check_in_local_time"], "check_in_local_time")[0]
        if canonical.get("check_in_local_time") is not None
        else None
    )
    co_time: time | None = (
        parse_local_time_strict(canonical["check_out_local_time"], "check_out_local_time")[0]
        if canonical.get("check_out_local_time") is not None
        else None
    )
    lodging_rec = StoredTripLodging(
        id=entity_id,
        plan_id=plan.id,
        trip_id=trip.id,
        scope_id=trip.scope_id,
        owner_account_id=account_id,
        leg_key=canonical["leg_key"],
        name=canonical["name"],
        address=canonical["address"],
        latitude=float(canonical["latitude"]) if canonical.get("latitude") is not None else None,
        longitude=float(canonical["longitude"]) if canonical.get("longitude") is not None else None,
        check_in_local_date=date.fromisoformat(canonical["check_in_local_date"]),
        check_in_local_time=ci_time,
        check_out_local_date=date.fromisoformat(canonical["check_out_local_date"]),
        check_out_local_time=co_time,
        iana_timezone=canonical["iana_timezone"],
        occupants=canonical["occupants"],
        estimated_minor=(
            int(canonical["estimated_minor"])
            if canonical.get("estimated_minor") is not None
            else None
        ),
        booking_id=booking_uuid,
        notes=canonical["notes"],
        version=1 if existing is None else existing.version + 1,
        deleted_at=None,
        created_at=existing.created_at if existing is not None else now,
        updated_at=now,
    )
    try:
        persisted = (
            await domain_uow.itinerary.create_lodging(lodging_rec)
            if existing is None
            else await domain_uow.itinerary.update_lodging(lodging_rec)
        )
    except DuplicateLodgingIdentifierError as exc:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Lodging identifier already exists.",
        ) from exc

    affected = [
        await _emit_change(
            domain_uow,
            scope_id=trip.scope_id,
            entity_type="trip_lodging",
            entity_id=persisted.id,
            change_type=SyncChangeType.UPSERT,
            entity_version=persisted.version,
            operation_id=operation_id,
            payload_dto=persisted.to_sync_dto(),
            deleted_at=None,
            now=now,
        )
    ]
    await domain_uow.record_audit(
        principal=auth_principal,
        action="sync.command.lodging.upsert",
        target_type="trip_lodging",
        target_id=str(persisted.id),
        before_version=existing.version if existing is not None else None,
        after_version=persisted.version,
        request_id=request_id,
        correlation_id=correlation_id,
        operation_id=operation_id,
        metadata={"entity_type": "trip_lodging", "affected_count": len(affected)},
    )
    return _build_b2_output(
        operation_id=operation_id,
        primary_entity_type="trip_lodging",
        primary_entity_id=persisted.id,
        trip=trip,
        primary_version=persisted.version,
        primary_deleted_at=None,
        affected=affected,
        now=now,
        status_code=201 if is_create else 200,
        ctx=ctx,
    )


async def _handle_lodging_delete(
    *,
    domain_uow: SyncUnitOfWork,
    auth_principal: Principal,
    entity_id: UUID,
    target_trip_id: UUID,
    base_version: int,
    operation_id: str,
    now: datetime,
    request_id: str | None,
    correlation_id: str | None,
    ctx: CommandExecutionContext,
) -> SyncIdempotentOutput:
    trip, plan = await _lock_trip_and_plan(domain_uow, trip_id=target_trip_id)
    existing = await domain_uow.itinerary.get_lodging_for_update(lodging_id=entity_id)
    if existing is None or existing.trip_id != trip.id or existing.plan_id != plan.id:
        raise AppError(code=ErrorCode.NOT_FOUND, detail="Lodging was not found.")
    if existing.deleted_at is not None or existing.version != base_version:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Lodging version conflict; refresh and retry.",
            extensions={
                "conflict_entity_type": "trip_lodging",
                "conflict_entity_id": str(existing.id),
                "server_version": existing.version,
                "server_snapshot": existing.to_sync_dto(),
            },
        )
    deleted = replace(existing, deleted_at=now, version=existing.version + 1, updated_at=now)
    persisted = await domain_uow.itinerary.update_lodging(deleted)
    affected = [
        await _emit_change(
            domain_uow,
            scope_id=trip.scope_id,
            entity_type="trip_lodging",
            entity_id=persisted.id,
            change_type=SyncChangeType.TOMBSTONE,
            entity_version=persisted.version,
            operation_id=operation_id,
            payload_dto=persisted.to_tombstone_dto(),
            deleted_at=persisted.deleted_at,
            now=now,
        )
    ]
    await domain_uow.record_audit(
        principal=auth_principal,
        action="sync.command.lodging.delete",
        target_type="trip_lodging",
        target_id=str(persisted.id),
        before_version=existing.version,
        after_version=persisted.version,
        request_id=request_id,
        correlation_id=correlation_id,
        operation_id=operation_id,
        metadata={"entity_type": "trip_lodging", "affected_count": len(affected)},
    )
    return _build_b2_output(
        operation_id=operation_id,
        primary_entity_type="trip_lodging",
        primary_entity_id=persisted.id,
        trip=trip,
        primary_version=persisted.version,
        primary_deleted_at=persisted.deleted_at,
        affected=affected,
        now=now,
        status_code=200,
        ctx=ctx,
    )


# ---------------------------------------------------------------------------
# Checklist Handlers (4 — Decoupled from TripPlan structural locks!)
# ---------------------------------------------------------------------------


async def _load_active_trip_for_checklist(domain_uow: SyncUnitOfWork, *, trip_id: UUID) -> Trip:
    """Verify active owned Trip WITHOUT locking Trip or TripPlan."""
    trip = await domain_uow.sync.get_trip_by_id(trip_id=trip_id)
    if trip is None:
        raise AppError(code=ErrorCode.NOT_FOUND, detail="The requested trip was not found.")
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
    return trip


async def _validate_checklist_links(
    domain_uow: SyncUnitOfWork,
    *,
    trip_id: UUID,
    linked_place_id: str | None,
    linked_booking_id: str | None,
) -> tuple[UUID | None, UUID | None]:
    place_uuid: UUID | None = None
    if linked_place_id is not None:
        place_uuid = UUID(linked_place_id)
        pl = await domain_uow.places.get_place_by_id(place_id=place_uuid)
        if pl is None or pl.deleted_at is not None:
            raise b2_val_err(
                "body.payload.linked_place_id",
                "value_error",
                "Referenced place was not found or is not accessible.",
                blocking_reasons=["CROSS_SCOPE_REFERENCE"],
            )
    booking_uuid: UUID | None = None
    if linked_booking_id is not None:
        booking_uuid = UUID(linked_booking_id)
        bk = await domain_uow.itinerary.get_booking_by_id(booking_id=booking_uuid)
        if bk is None or bk.deleted_at is not None or bk.trip_id != trip_id:
            raise b2_val_err(
                "body.payload.linked_booking_id",
                "value_error",
                "Referenced booking was not found for this trip.",
                blocking_reasons=["CROSS_SCOPE_REFERENCE"],
            )
    return place_uuid, booking_uuid


async def _handle_checklist_create(
    *,
    domain_uow: SyncUnitOfWork,
    auth_principal: Principal,
    account_id: UUID,
    entity_id: UUID,
    target_trip_id: UUID,
    canonical: Mapping[str, Any],
    operation_id: str,
    now: datetime,
    request_id: str | None,
    correlation_id: str | None,
    ctx: CommandExecutionContext,
) -> SyncIdempotentOutput:
    trip = await _load_active_trip_for_checklist(domain_uow, trip_id=target_trip_id)
    existing = await domain_uow.execution.get_checklist_item_by_id(item_id=entity_id)
    if existing is not None:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Checklist item identifier already exists.",
            extensions={
                "conflict_entity_type": "checklist_item",
                "conflict_entity_id": str(existing.id),
                "server_version": existing.version,
                "server_snapshot": existing.to_sync_dto(),
            },
        )
    place_uuid, booking_uuid = await _validate_checklist_links(
        domain_uow,
        trip_id=trip.id,
        linked_place_id=canonical.get("linked_place_id"),
        linked_booking_id=canonical.get("linked_booking_id"),
    )
    due_date_obj = date.fromisoformat(canonical["due_date"]) if canonical.get("due_date") else None
    item = StoredChecklistItem(
        id=entity_id,
        trip_id=trip.id,
        scope_id=trip.scope_id,
        owner_account_id=account_id,
        title=canonical["title"],
        status="NOT_STARTED",
        phase=cast(ChecklistPhase, canonical["phase"]),
        due_date=due_date_obj,
        notes=canonical["notes"],
        linked_place_id=place_uuid,
        linked_booking_id=booking_uuid,
        version=1,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    try:
        persisted = await domain_uow.execution.create_checklist_item(item)
    except DuplicateChecklistIdentifierError as exc:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Checklist item identifier already exists.",
        ) from exc

    affected = [
        await _emit_change(
            domain_uow,
            scope_id=trip.scope_id,
            entity_type="checklist_item",
            entity_id=persisted.id,
            change_type=SyncChangeType.UPSERT,
            entity_version=persisted.version,
            operation_id=operation_id,
            payload_dto=persisted.to_sync_dto(),
            deleted_at=None,
            now=now,
        )
    ]
    await _enqueue_checklist_outbox_intents(
        domain_uow,
        account_id=account_id,
        item=persisted,
        now=now,
        cancel_existing=False,
    )
    await domain_uow.record_audit(
        principal=auth_principal,
        action="sync.command.checklist.item.create",
        target_type="checklist_item",
        target_id=str(persisted.id),
        before_version=None,
        after_version=persisted.version,
        request_id=request_id,
        correlation_id=correlation_id,
        operation_id=operation_id,
        metadata={"entity_type": "checklist_item", "affected_count": len(affected)},
    )
    return _build_b2_output(
        operation_id=operation_id,
        primary_entity_type="checklist_item",
        primary_entity_id=persisted.id,
        trip=trip,
        primary_version=persisted.version,
        primary_deleted_at=None,
        affected=affected,
        now=now,
        status_code=201,
        ctx=ctx,
    )


async def _handle_checklist_update(
    *,
    domain_uow: SyncUnitOfWork,
    auth_principal: Principal,
    account_id: UUID,
    entity_id: UUID,
    target_trip_id: UUID,
    base_version: int,
    canonical: Mapping[str, Any],
    operation_id: str,
    now: datetime,
    request_id: str | None,
    correlation_id: str | None,
    ctx: CommandExecutionContext,
) -> SyncIdempotentOutput:
    trip = await _load_active_trip_for_checklist(domain_uow, trip_id=target_trip_id)
    existing = await domain_uow.execution.get_checklist_item_for_update(item_id=entity_id)
    if existing is None or existing.trip_id != trip.id:
        raise AppError(code=ErrorCode.NOT_FOUND, detail="Checklist item was not found.")
    if existing.deleted_at is not None or existing.version != base_version:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Checklist item version conflict; refresh and retry.",
            extensions={
                "conflict_entity_type": "checklist_item",
                "conflict_entity_id": str(existing.id),
                "server_version": existing.version,
                "server_snapshot": existing.to_sync_dto(),
            },
        )
    patch: Mapping[str, Any] = canonical["patch"]
    new_place_ref = (
        patch["linked_place_id"]
        if "linked_place_id" in patch
        else (str(existing.linked_place_id) if existing.linked_place_id is not None else None)
    )
    new_bk_ref = (
        patch["linked_booking_id"]
        if "linked_booking_id" in patch
        else (str(existing.linked_booking_id) if existing.linked_booking_id is not None else None)
    )
    place_uuid, booking_uuid = await _validate_checklist_links(
        domain_uow,
        trip_id=trip.id,
        linked_place_id=new_place_ref,
        linked_booking_id=new_bk_ref,
    )
    if "due_date" in patch:
        new_due = date.fromisoformat(patch["due_date"]) if patch["due_date"] is not None else None
    else:
        new_due = existing.due_date

    updated = replace(
        existing,
        title=patch.get("title", existing.title),
        phase=cast(ChecklistPhase, patch.get("phase", existing.phase)),
        due_date=new_due,
        notes=patch.get("notes", existing.notes),
        linked_place_id=place_uuid,
        linked_booking_id=booking_uuid,
        version=existing.version + 1,
        updated_at=now,
    )
    persisted = await domain_uow.execution.update_checklist_item(updated)
    affected = [
        await _emit_change(
            domain_uow,
            scope_id=trip.scope_id,
            entity_type="checklist_item",
            entity_id=persisted.id,
            change_type=SyncChangeType.UPSERT,
            entity_version=persisted.version,
            operation_id=operation_id,
            payload_dto=persisted.to_sync_dto(),
            deleted_at=None,
            now=now,
        )
    ]
    if "due_date" in patch:
        await _enqueue_checklist_outbox_intents(
            domain_uow,
            account_id=account_id,
            item=persisted,
            now=now,
            cancel_existing=True,
        )
    await domain_uow.record_audit(
        principal=auth_principal,
        action="sync.command.checklist.item.update",
        target_type="checklist_item",
        target_id=str(persisted.id),
        before_version=existing.version,
        after_version=persisted.version,
        request_id=request_id,
        correlation_id=correlation_id,
        operation_id=operation_id,
        metadata={"entity_type": "checklist_item", "affected_count": len(affected)},
    )
    return _build_b2_output(
        operation_id=operation_id,
        primary_entity_type="checklist_item",
        primary_entity_id=persisted.id,
        trip=trip,
        primary_version=persisted.version,
        primary_deleted_at=None,
        affected=affected,
        now=now,
        status_code=200,
        ctx=ctx,
    )


async def _handle_checklist_set_status(
    *,
    domain_uow: SyncUnitOfWork,
    auth_principal: Principal,
    account_id: UUID,
    entity_id: UUID,
    target_trip_id: UUID,
    base_version: int,
    canonical: Mapping[str, Any],
    operation_id: str,
    now: datetime,
    request_id: str | None,
    correlation_id: str | None,
    ctx: CommandExecutionContext,
) -> SyncIdempotentOutput:
    """Update checklist item status; NEVER auto-creates a Booking."""
    trip = await _load_active_trip_for_checklist(domain_uow, trip_id=target_trip_id)
    existing = await domain_uow.execution.get_checklist_item_for_update(item_id=entity_id)
    if existing is None or existing.trip_id != trip.id:
        raise AppError(code=ErrorCode.NOT_FOUND, detail="Checklist item was not found.")
    if existing.deleted_at is not None or existing.version != base_version:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Checklist item version conflict; refresh and retry.",
            extensions={
                "conflict_entity_type": "checklist_item",
                "conflict_entity_id": str(existing.id),
                "server_version": existing.version,
                "server_snapshot": existing.to_sync_dto(),
            },
        )
    new_status = cast(ChecklistStatus, canonical["status"])
    updated = replace(
        existing,
        status=new_status,
        version=existing.version + 1,
        updated_at=now,
    )
    persisted = await domain_uow.execution.update_checklist_item(updated)
    affected = [
        await _emit_change(
            domain_uow,
            scope_id=trip.scope_id,
            entity_type="checklist_item",
            entity_id=persisted.id,
            change_type=SyncChangeType.UPSERT,
            entity_version=persisted.version,
            operation_id=operation_id,
            payload_dto=persisted.to_sync_dto(),
            deleted_at=None,
            now=now,
        )
    ]
    await _enqueue_checklist_outbox_intents(
        domain_uow,
        account_id=account_id,
        item=persisted,
        now=now,
        cancel_existing=True,
    )
    await domain_uow.record_audit(
        principal=auth_principal,
        action="sync.command.checklist.item.set_status",
        target_type="checklist_item",
        target_id=str(persisted.id),
        before_version=existing.version,
        after_version=persisted.version,
        request_id=request_id,
        correlation_id=correlation_id,
        operation_id=operation_id,
        metadata={"entity_type": "checklist_item", "affected_count": len(affected)},
    )
    return _build_b2_output(
        operation_id=operation_id,
        primary_entity_type="checklist_item",
        primary_entity_id=persisted.id,
        trip=trip,
        primary_version=persisted.version,
        primary_deleted_at=None,
        affected=affected,
        now=now,
        status_code=200,
        ctx=ctx,
    )


async def _handle_checklist_delete(
    *,
    domain_uow: SyncUnitOfWork,
    auth_principal: Principal,
    account_id: UUID,
    entity_id: UUID,
    target_trip_id: UUID,
    base_version: int,
    operation_id: str,
    now: datetime,
    request_id: str | None,
    correlation_id: str | None,
    ctx: CommandExecutionContext,
) -> SyncIdempotentOutput:
    trip = await _load_active_trip_for_checklist(domain_uow, trip_id=target_trip_id)
    existing = await domain_uow.execution.get_checklist_item_for_update(item_id=entity_id)
    if existing is None or existing.trip_id != trip.id:
        raise AppError(code=ErrorCode.NOT_FOUND, detail="Checklist item was not found.")
    if existing.deleted_at is not None or existing.version != base_version:
        raise AppError(
            code=ErrorCode.VERSION_CONFLICT,
            detail="Checklist item version conflict; refresh and retry.",
            extensions={
                "conflict_entity_type": "checklist_item",
                "conflict_entity_id": str(existing.id),
                "server_version": existing.version,
                "server_snapshot": existing.to_sync_dto(),
            },
        )
    deleted = replace(existing, deleted_at=now, version=existing.version + 1, updated_at=now)
    persisted = await domain_uow.execution.update_checklist_item(deleted)
    affected = [
        await _emit_change(
            domain_uow,
            scope_id=trip.scope_id,
            entity_type="checklist_item",
            entity_id=persisted.id,
            change_type=SyncChangeType.TOMBSTONE,
            entity_version=persisted.version,
            operation_id=operation_id,
            payload_dto=persisted.to_tombstone_dto(),
            deleted_at=persisted.deleted_at,
            now=now,
        )
    ]
    await _enqueue_checklist_outbox_intents(
        domain_uow,
        account_id=account_id,
        item=persisted,
        now=now,
        cancel_existing=True,
    )
    await domain_uow.record_audit(
        principal=auth_principal,
        action="sync.command.checklist.item.delete",
        target_type="checklist_item",
        target_id=str(persisted.id),
        before_version=existing.version,
        after_version=persisted.version,
        request_id=request_id,
        correlation_id=correlation_id,
        operation_id=operation_id,
        metadata={"entity_type": "checklist_item", "affected_count": len(affected)},
    )
    return _build_b2_output(
        operation_id=operation_id,
        primary_entity_type="checklist_item",
        primary_entity_id=persisted.id,
        trip=trip,
        primary_version=persisted.version,
        primary_deleted_at=persisted.deleted_at,
        affected=affected,
        now=now,
        status_code=200,
        ctx=ctx,
    )
