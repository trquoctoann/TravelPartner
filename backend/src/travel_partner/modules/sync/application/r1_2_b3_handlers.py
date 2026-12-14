"""Authoritative R1.2-B3 Trip lifecycle, boundary, restore, and settings sync handlers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast
from uuid import UUID, uuid4

from travel_partner.core.auth import Principal
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.preview_tokens import (
    DEFAULT_PREVIEW_TTL_SECONDS,
    PreviewTokenClaims,
    PreviewTokenSigner,
)
from travel_partner.modules.itinerary.domain.records import (
    StoredBooking,
    StoredNeedsReviewEntry,
    StoredScheduleItem,
    StoredTripPlan,
)
from travel_partner.modules.itinerary.domain.temporal import DEFAULT_TZ_PROVIDER, TzProvider
from travel_partner.modules.sync.application.ports import (
    SyncIdempotentOutput,
    SyncUnitOfWork,
)
from travel_partner.modules.sync.application.r1_1_handlers import CommandExecutionContext
from travel_partner.modules.sync.application.r1_2_b3_hooks import (
    cancel_plan_tzdb_outbox,
    reconcile_trip_lifecycle_outbox,
    schedule_future_restored_trip_reminders,
)
from travel_partner.modules.sync.domain.entities import (
    AffectedEntityAck,
    SyncChangeType,
    SyncCommandType,
)
from travel_partner.modules.trips.domain.entities import (
    LIFECYCLE_RULE_SET_VERSION,
    Trip,
    TripStatus,
    format_utc_iso,
)
from travel_partner.modules.trips.domain.lifecycle import (
    RestoreKind,
    TripBoundariesImpact,
    TripCancelImpact,
    apply_warning_settings_patch,
    compute_boundaries_impact,
    compute_cancel_impact,
    validate_manual_activate,
    validate_manual_complete,
    validate_trip_archive,
    validate_trip_cancel_state,
    validate_trip_restore,
)

_SETTINGS_KEYS: frozenset[str] = frozenset(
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


def _version_conflict(trip: Trip, detail: str) -> AppError:
    return AppError(
        code=ErrorCode.VERSION_CONFLICT,
        detail=detail,
        extensions={
            "conflict_entity_type": "trip",
            "conflict_entity_id": str(trip.id),
            "server_version": trip.version,
            "server_snapshot": trip.to_v3_sync_dto(),
        },
    )


def _sign_b3_preview(
    signer: PreviewTokenSigner,
    *,
    kind: Literal["trip_cancel", "trip_boundaries"],
    account_id: UUID,
    trip: Trip,
    rule_set_version: str,
    preview_input_hash: str,
    now: datetime,
) -> tuple[str, datetime]:
    expires_at = now.astimezone(UTC) + timedelta(seconds=DEFAULT_PREVIEW_TTL_SECONDS)
    token = signer.sign(
        PreviewTokenClaims(
            kind=kind,
            account_id=str(account_id),
            trip_id=str(trip.id),
            entity_id=str(trip.id),
            base_revision=trip.version,
            rule_set_version=rule_set_version,
            preview_input_hash=preview_input_hash,
            expires_at_utc=expires_at,
        )
    )
    return token, expires_at


def _verify_optional_b3_preview_token(
    signer: PreviewTokenSigner,
    *,
    raw_token: str | None,
    expected_kind: Literal["trip_cancel", "trip_boundaries"],
    account_id: UUID,
    trip: Trip,
    current_rule_set_version: str,
    payload_preview_hash: str,
    now: datetime,
) -> str | None:
    if raw_token is None:
        return None
    claims = signer.verify(raw_token)
    if claims is None:
        return "REPREVIEW_REQUIRED_INVALID_TOKEN"
    if (
        claims.kind != expected_kind
        or claims.account_id != str(account_id)
        or claims.trip_id != str(trip.id)
        or claims.entity_id != str(trip.id)
    ):
        return "REPREVIEW_REQUIRED_TOKEN_SCOPE_MISMATCH"
    if claims.expires_at_utc < now.astimezone(UTC):
        return "REPREVIEW_REQUIRED_TOKEN_EXPIRED"
    if claims.rule_set_version != current_rule_set_version:
        return "REPREVIEW_REQUIRED_RULE_SET_UPGRADED"
    if claims.base_revision != trip.version:
        return "REPREVIEW_REQUIRED_STALE_REVISION"
    if claims.preview_input_hash != payload_preview_hash:
        return "REPREVIEW_REQUIRED_IMPACT_DRIFT"
    return None


def _build_b3_output(
    *,
    operation_id: str,
    trip: Trip,
    affected: list[AffectedEntityAck],
    now: datetime,
    ctx: CommandExecutionContext,
) -> SyncIdempotentOutput:
    ctx.trip = trip
    ctx.affected_entities = list(affected)
    highest_seq = max(item.change_seq for item in affected)
    return SyncIdempotentOutput(
        status_code=200,
        response_payload={
            "operation_id": operation_id,
            "entity_type": "trip",
            "entity_id": str(trip.id),
            "trip_id": str(trip.id),
            "scope_id": trip.scope_id,
            "version": trip.version,
            "change_seq": highest_seq,
            "deleted_at": format_utc_iso(trip.deleted_at) if trip.deleted_at is not None else None,
            "applied_at": format_utc_iso(now),
            "affected_entities": [item.to_idempotency_metadata() for item in affected],
        },
    )


def _parse_iso_optional(raw: Any) -> datetime | None:
    if raw is None:
        return None
    return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).astimezone(UTC)


async def build_trip_cancel_preview(
    uow: SyncUnitOfWork,
    *,
    account_id: UUID,
    trip: Trip,
    now: datetime,
    preview_token_signer: PreviewTokenSigner,
    rule_set_version: str = LIFECYCLE_RULE_SET_VERSION,
) -> tuple[TripCancelImpact, str, datetime]:
    """Read-only Phase-1 impact preview for cancelling a Trip (zero DB writes)."""
    validate_trip_cancel_state(trip)
    plan = await uow.itinerary.get_plan_by_trip_id(trip_id=trip.id)
    bookings = (
        await uow.itinerary.list_bookings_for_plan(plan_id=plan.id) if plan is not None else []
    )
    schedule_items = (
        await uow.itinerary.list_schedule_items_for_plan(plan_id=plan.id)
        if plan is not None
        else []
    )
    checklist_items = await uow.execution.list_checklist_items_for_trip(trip_id=trip.id)
    budget = await uow.finance.get_budget_state_by_trip_id(trip_id=trip.id)

    impact = compute_cancel_impact(
        trip=trip,
        bookings=bookings,
        schedule_items=schedule_items,
        checklist_items=checklist_items,
        budget=budget,
        now=now,
        rule_set_version=rule_set_version,
    )
    token, expires_at = _sign_b3_preview(
        preview_token_signer,
        kind="trip_cancel",
        account_id=account_id,
        trip=trip,
        rule_set_version=rule_set_version,
        preview_input_hash=impact.preview_input_hash,
        now=now,
    )
    return impact, token, expires_at


async def build_trip_boundaries_preview(
    uow: SyncUnitOfWork,
    *,
    account_id: UUID,
    trip: Trip,
    parsed_bounds: Mapping[str, Any],
    provided_fields: set[str],
    now: datetime,
    preview_token_signer: PreviewTokenSigner,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
    rule_set_version: str = LIFECYCLE_RULE_SET_VERSION,
) -> tuple[TripBoundariesImpact, str, datetime]:
    """Read-only Phase-1 boundary impact preview for trip.update_boundaries (zero DB writes)."""
    next_start_utc = (
        _parse_iso_optional(parsed_bounds.get("start_at_utc"))
        if "start_at_utc" in provided_fields
        else trip.start_at_utc
    )
    next_end_utc = (
        _parse_iso_optional(parsed_bounds.get("end_at_utc"))
        if "end_at_utc" in provided_fields
        else trip.end_at_utc
    )
    next_start_tz = (
        cast(str | None, parsed_bounds.get("start_timezone"))
        if "start_timezone" in provided_fields
        else trip.start_timezone
    )
    next_end_tz = (
        cast(str | None, parsed_bounds.get("end_timezone"))
        if "end_timezone" in provided_fields
        else trip.end_timezone
    )

    plan = await uow.itinerary.get_plan_by_trip_id(trip_id=trip.id)
    bookings = (
        await uow.itinerary.list_bookings_for_plan(plan_id=plan.id) if plan is not None else []
    )
    schedule_items = (
        await uow.itinerary.list_schedule_items_for_plan(plan_id=plan.id)
        if plan is not None
        else []
    )
    lodgings = (
        await uow.itinerary.list_lodgings_for_plan(plan_id=plan.id) if plan is not None else []
    )

    impact = compute_boundaries_impact(
        trip=trip,
        plan=plan,
        bookings=bookings,
        schedule_items=schedule_items,
        lodgings=lodgings,
        new_start_at_utc=next_start_utc,
        new_end_at_utc=next_end_utc,
        new_start_timezone=next_start_tz,
        new_end_timezone=next_end_tz,
        now=now,
        tz_provider=tz_provider,
        rule_set_version=rule_set_version,
    )
    token, expires_at = _sign_b3_preview(
        preview_token_signer,
        kind="trip_boundaries",
        account_id=account_id,
        trip=trip,
        rule_set_version=rule_set_version,
        preview_input_hash=impact.preview_input_hash,
        now=now,
    )
    return impact, token, expires_at


async def _park_out_of_range_hard_bookings_for_boundary_shift(
    domain_uow: SyncUnitOfWork,
    *,
    trip: Trip,
    plan: StoredTripPlan,
    bookings: list[StoredBooking],
    schedule_items: list[StoredScheduleItem],
    out_of_range_hb_ids: tuple[str, ...],
    operation_id: str,
    now: datetime,
    affected: list[AffectedEntityAck],
) -> None:
    """Park confirmed out-of-range PLANNING HardBookings into NEEDS_REVIEW without shifting UTC."""
    target_hb_set = set(out_of_range_hb_ids)
    if not target_hb_set:
        return

    updated_bks: list[StoredBooking] = []
    parked_bk_ids: set[UUID] = set()
    parked_bk_keys: set[str] = set()
    for bk in bookings:
        if bk.deleted_at is None and bk.status != "CANCELLED" and str(bk.id) in target_hb_set:
            parked_bk_ids.add(bk.id)
            parked_bk_keys.add(bk.booking_key)
            if bk.status != "NEEDS_REVIEW" or bk.scheduled_day is not None:
                parked_bk = replace(
                    bk,
                    status="NEEDS_REVIEW",
                    scheduled_day=None,
                    version=bk.version + 1,
                    updated_at=now,
                )
                saved_bk = await domain_uow.itinerary.update_booking(parked_bk)
                updated_bks.append(saved_bk)
                bk_dto = saved_bk.to_sync_dto()
                bk_ch = await domain_uow.sync.append_sync_change(
                    scope_id=trip.scope_id,
                    entity_type="booking",
                    entity_id=saved_bk.id,
                    change_type=SyncChangeType.UPSERT.value,
                    entity_version=saved_bk.version,
                    origin_operation_id=operation_id,
                    payload_json=bk_dto,
                    occurred_at=now,
                )
                affected.append(
                    AffectedEntityAck(
                        entity_type="booking",
                        entity_id=saved_bk.id,
                        scope_id=trip.scope_id,
                        committed_version=saved_bk.version,
                        change_seq=bk_ch.change_seq,
                        deleted_at=None,
                        snapshot=bk_dto,
                    )
                )
                continue
        updated_bks.append(bk)

    updated_sis: list[StoredScheduleItem] = []
    for si in schedule_items:
        is_target = si.deleted_at is None and (
            si.item_key in target_hb_set
            or (si.booking_id is not None and si.booking_id in parked_bk_ids)
            or (si.booking_key is not None and si.booking_key in parked_bk_keys)
        )
        if is_target and (si.plan_status != "NEEDS_REVIEW" or si.day_index is not None):
            parked_si = replace(
                si,
                plan_status="NEEDS_REVIEW",
                day_index=None,
                day_trip_key=None,
                version=si.version + 1,
                updated_at=now,
            )
            saved_si = await domain_uow.itinerary.update_schedule_item(parked_si)
            updated_sis.append(saved_si)
            si_dto = saved_si.to_sync_dto()
            si_ch = await domain_uow.sync.append_sync_change(
                scope_id=trip.scope_id,
                entity_type="schedule_item",
                entity_id=saved_si.id,
                change_type=SyncChangeType.UPSERT.value,
                entity_version=saved_si.version,
                origin_operation_id=operation_id,
                payload_json=si_dto,
                occurred_at=now,
            )
            affected.append(
                AffectedEntityAck(
                    entity_type="schedule_item",
                    entity_id=saved_si.id,
                    scope_id=trip.scope_id,
                    committed_version=saved_si.version,
                    change_seq=si_ch.change_seq,
                    deleted_at=None,
                    snapshot=si_dto,
                )
            )
            continue
        updated_sis.append(si)

    # Record NeedsReview entries and bump trip_plan revision with refreshed v2 projections.
    nr_by_key: dict[str, StoredNeedsReviewEntry] = {nr.entry_key: nr for nr in plan.needs_review}
    for src_id in sorted(target_hb_set):
        ek = f"bnd-hb-{src_id}"[:96]
        prev = nr_by_key.get(ek)
        nr_by_key[ek] = StoredNeedsReviewEntry(
            id=prev.id if prev is not None else uuid4(),
            plan_id=plan.id,
            entry_key=ek,
            source_kind="HARD_BOOKING",
            source_id=src_id[:96],
            reason="HARD_BOOKING_OUTSIDE_TRIP_BOUNDARIES",
            original_target_id=src_id[:96],
            resolution_status="OPEN",
            resolved_at=None,
        )

    next_rev = plan.plan_revision + 1
    saved_plan = await domain_uow.itinerary.refresh_plan_projections_and_bump_revision(
        plan_id=plan.id,
        new_plan_revision=next_rev,
        new_plan_revision_id=f"{plan.id}-rev-{next_rev}",
        updated_at=now,
        updated_needs_review=tuple(sorted(nr_by_key.values(), key=lambda x: x.entry_key)),
    )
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
    affected.append(
        AffectedEntityAck(
            entity_type="trip_plan",
            entity_id=saved_plan.id,
            scope_id=trip.scope_id,
            committed_version=saved_plan.plan_revision,
            change_seq=plan_ch.change_seq,
            deleted_at=None,
            snapshot=plan_dto,
        )
    )


async def _rehydrate_restored_trip_children(
    domain_uow: SyncUnitOfWork,
    *,
    trip: Trip,
    operation_id: str,
    now: datetime,
    affected: list[AffectedEntityAck],
) -> int:
    """Emit sync_changes UPSERTs for all retained non-deleted children of a TRASH-restored trip."""
    rehydrated_count = 0

    routes = await domain_uow.exploration.list_routes_for_trip(
        trip_id=trip.id, include_deleted=False
    )
    for route in sorted(routes, key=lambda r: str(r.id)):
        dto = route.to_sync_dto()
        ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="candidate_route",
            entity_id=route.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=route.version,
            origin_operation_id=operation_id,
            payload_json=dto,
            occurred_at=now,
        )
        affected.append(
            AffectedEntityAck(
                entity_type="candidate_route",
                entity_id=route.id,
                scope_id=trip.scope_id,
                committed_version=route.version,
                change_seq=ch.change_seq,
                deleted_at=None,
                snapshot=dto,
            )
        )
        rehydrated_count += 1

    plan = await domain_uow.itinerary.get_plan_by_trip_id(trip_id=trip.id)
    if plan is not None:
        p_dto = plan.to_sync_dto()
        p_ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="trip_plan",
            entity_id=plan.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=plan.plan_revision,
            origin_operation_id=operation_id,
            payload_json=p_dto,
            occurred_at=now,
        )
        affected.append(
            AffectedEntityAck(
                entity_type="trip_plan",
                entity_id=plan.id,
                scope_id=trip.scope_id,
                committed_version=plan.plan_revision,
                change_seq=p_ch.change_seq,
                deleted_at=None,
                snapshot=p_dto,
            )
        )
        rehydrated_count += 1

        for bk in sorted(
            (
                b
                for b in await domain_uow.itinerary.list_bookings_for_plan(plan_id=plan.id)
                if b.deleted_at is None
            ),
            key=lambda x: str(x.id),
        ):
            b_dto = bk.to_sync_dto()
            b_ch = await domain_uow.sync.append_sync_change(
                scope_id=trip.scope_id,
                entity_type="booking",
                entity_id=bk.id,
                change_type=SyncChangeType.UPSERT.value,
                entity_version=bk.version,
                origin_operation_id=operation_id,
                payload_json=b_dto,
                occurred_at=now,
            )
            affected.append(
                AffectedEntityAck(
                    entity_type="booking",
                    entity_id=bk.id,
                    scope_id=trip.scope_id,
                    committed_version=bk.version,
                    change_seq=b_ch.change_seq,
                    deleted_at=None,
                    snapshot=b_dto,
                )
            )
            rehydrated_count += 1

        for si in sorted(
            (
                s
                for s in await domain_uow.itinerary.list_schedule_items_for_plan(plan_id=plan.id)
                if s.deleted_at is None
            ),
            key=lambda x: str(x.id),
        ):
            s_dto = si.to_sync_dto()
            s_ch = await domain_uow.sync.append_sync_change(
                scope_id=trip.scope_id,
                entity_type="schedule_item",
                entity_id=si.id,
                change_type=SyncChangeType.UPSERT.value,
                entity_version=si.version,
                origin_operation_id=operation_id,
                payload_json=s_dto,
                occurred_at=now,
            )
            affected.append(
                AffectedEntityAck(
                    entity_type="schedule_item",
                    entity_id=si.id,
                    scope_id=trip.scope_id,
                    committed_version=si.version,
                    change_seq=s_ch.change_seq,
                    deleted_at=None,
                    snapshot=s_dto,
                )
            )
            rehydrated_count += 1

        for lg in sorted(
            (
                x
                for x in await domain_uow.itinerary.list_lodgings_for_plan(plan_id=plan.id)
                if x.deleted_at is None
            ),
            key=lambda x: str(x.id),
        ):
            l_dto = lg.to_sync_dto()
            l_ch = await domain_uow.sync.append_sync_change(
                scope_id=trip.scope_id,
                entity_type="trip_lodging",
                entity_id=lg.id,
                change_type=SyncChangeType.UPSERT.value,
                entity_version=lg.version,
                origin_operation_id=operation_id,
                payload_json=l_dto,
                occurred_at=now,
            )
            affected.append(
                AffectedEntityAck(
                    entity_type="trip_lodging",
                    entity_id=lg.id,
                    scope_id=trip.scope_id,
                    committed_version=lg.version,
                    change_seq=l_ch.change_seq,
                    deleted_at=None,
                    snapshot=l_dto,
                )
            )
            rehydrated_count += 1

    budget = await domain_uow.finance.get_budget_state_by_trip_id(trip_id=trip.id)
    if budget is not None:
        bg_dto = budget.to_sync_dto()
        bg_ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="trip_budget",
            entity_id=budget.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=budget.version,
            origin_operation_id=operation_id,
            payload_json=bg_dto,
            occurred_at=now,
        )
        affected.append(
            AffectedEntityAck(
                entity_type="trip_budget",
                entity_id=budget.id,
                scope_id=trip.scope_id,
                committed_version=budget.version,
                change_seq=bg_ch.change_seq,
                deleted_at=None,
                snapshot=bg_dto,
            )
        )
        rehydrated_count += 1

    for wl in sorted(
        (
            w
            for w in await domain_uow.places.list_wishlist_items_for_trip(trip_id=trip.id)
            if w.deleted_at is None
        ),
        key=lambda x: str(x.id),
    ):
        w_dto = wl.to_sync_dto()
        w_ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="wishlist_item",
            entity_id=wl.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=wl.version,
            origin_operation_id=operation_id,
            payload_json=w_dto,
            occurred_at=now,
        )
        affected.append(
            AffectedEntityAck(
                entity_type="wishlist_item",
                entity_id=wl.id,
                scope_id=trip.scope_id,
                committed_version=wl.version,
                change_seq=w_ch.change_seq,
                deleted_at=None,
                snapshot=w_dto,
            )
        )
        rehydrated_count += 1

    for cl in sorted(
        (
            c
            for c in await domain_uow.execution.list_checklist_items_for_trip(trip_id=trip.id)
            if c.deleted_at is None
        ),
        key=lambda x: str(x.id),
    ):
        c_dto = cl.to_sync_dto()
        c_ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="checklist_item",
            entity_id=cl.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=cl.version,
            origin_operation_id=operation_id,
            payload_json=c_dto,
            occurred_at=now,
        )
        affected.append(
            AffectedEntityAck(
                entity_type="checklist_item",
                entity_id=cl.id,
                scope_id=trip.scope_id,
                committed_version=cl.version,
                change_seq=c_ch.change_seq,
                deleted_at=None,
                snapshot=c_dto,
            )
        )
        rehydrated_count += 1

    return rehydrated_count


async def execute_r1_2_b3_sync_command(
    *,
    domain_uow: SyncUnitOfWork,
    command_type: SyncCommandType,
    auth_principal: Principal,
    account_id: UUID,
    entity_id: UUID,
    base_version: int | None,
    canonical: Mapping[str, Any],
    operation_id: str,
    device_id: str,
    now: datetime,
    request_id: str | None,
    correlation_id: str | None,
    ctx: CommandExecutionContext,
    preview_token_signer: PreviewTokenSigner,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
    lifecycle_rule_set_version: str = LIFECYCLE_RULE_SET_VERSION,
) -> SyncIdempotentOutput:
    """Execute any of the 7 authoritative R1.2-B3 Sync v3 Trip commands inside one UoW."""
    trip = await domain_uow.sync.get_trip_for_update(trip_id=entity_id)
    if trip is None or trip.owner_account_id != account_id:
        raise AppError(
            code=ErrorCode.NOT_FOUND,
            detail="The requested trip was not found.",
        )

    # 1. trip.restore (ARCHIVE vs TRASH)
    if command_type == SyncCommandType.TRIP_RESTORE:
        restore_kind = cast(RestoreKind, canonical["restore_kind"])
        if trip.version != base_version:
            raise _version_conflict(trip, "Trip version does not match the current server version.")
        next_status, next_prev = validate_trip_restore(trip, restore_kind=restore_kind, now=now)
        updated_trip = await domain_uow.sync.update_trip(
            replace(
                trip,
                status=next_status,
                previous_status=next_prev,
                deleted_at=None,
                version=trip.version + 1,
                updated_at=now,
            )
        )
        trip_dto = updated_trip.to_v3_sync_dto()
        trip_ch = await domain_uow.sync.append_sync_change(
            scope_id=updated_trip.scope_id,
            entity_type="trip",
            entity_id=updated_trip.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=updated_trip.version,
            origin_operation_id=operation_id,
            payload_json=trip_dto,
            occurred_at=now,
        )
        affected: list[AffectedEntityAck] = [
            AffectedEntityAck(
                entity_type="trip",
                entity_id=updated_trip.id,
                scope_id=updated_trip.scope_id,
                committed_version=updated_trip.version,
                change_seq=trip_ch.change_seq,
                deleted_at=None,
                snapshot=trip_dto,
            )
        ]
        rehydrated = 0
        if restore_kind == "TRASH":
            rehydrated = await _rehydrate_restored_trip_children(
                domain_uow,
                trip=updated_trip,
                operation_id=operation_id,
                now=now,
                affected=affected,
            )
            await reconcile_trip_lifecycle_outbox(
                domain_uow,
                trip=updated_trip,
                now=now,
                previous_status=trip.status,
                request_id=request_id,
                correlation_id=correlation_id,
                operation_id=operation_id,
            )
            await schedule_future_restored_trip_reminders(
                domain_uow,
                trip=updated_trip,
                now=now,
                request_id=request_id,
                correlation_id=correlation_id,
                operation_id=operation_id,
            )
        else:
            # ARCHIVE restore returns to COMPLETED/CANCELLED: never revive reminders.
            await reconcile_trip_lifecycle_outbox(
                domain_uow,
                trip=updated_trip,
                now=now,
                previous_status=trip.status,
                request_id=request_id,
                correlation_id=correlation_id,
                operation_id=operation_id,
            )

        await domain_uow.record_audit(
            principal=auth_principal,
            action="trip.restored",
            target_type="trip",
            target_id=str(updated_trip.id),
            before_version=trip.version,
            after_version=updated_trip.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={
                "affected_count": rehydrated,
                "command_type": command_type.value,
                "device_id": device_id,
                "new_status": updated_trip.status.value,
                "outcome": "restored",
                "previous_status": trip.status.value,
                "restore_kind": restore_kind,
            },
        )
        return _build_b3_output(
            operation_id=operation_id,
            trip=updated_trip,
            affected=affected,
            now=now,
            ctx=ctx,
        )

    # All remaining B3 commands require a non-deleted trip.
    if trip.deleted_at is not None:
        raise _version_conflict(trip, "Trip has been soft-deleted on the server.")

    # 2. trip.activate
    if command_type == SyncCommandType.TRIP_ACTIVATE:
        if trip.version != base_version:
            raise _version_conflict(trip, "Trip version does not match the current server version.")
        validate_manual_activate(trip, now=now)
        updated_trip = await domain_uow.sync.update_trip(
            replace(
                trip,
                status=TripStatus.ACTIVE,
                version=trip.version + 1,
                updated_at=now,
            )
        )
        trip_dto = updated_trip.to_v3_sync_dto()
        trip_ch = await domain_uow.sync.append_sync_change(
            scope_id=updated_trip.scope_id,
            entity_type="trip",
            entity_id=updated_trip.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=updated_trip.version,
            origin_operation_id=operation_id,
            payload_json=trip_dto,
            occurred_at=now,
        )
        await reconcile_trip_lifecycle_outbox(
            domain_uow,
            trip=updated_trip,
            now=now,
            previous_status=trip.status,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="trip.activated",
            target_type="trip",
            target_id=str(updated_trip.id),
            before_version=trip.version,
            after_version=updated_trip.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={
                "command_type": command_type.value,
                "device_id": device_id,
                "new_status": updated_trip.status.value,
                "outcome": "activated",
                "previous_status": trip.status.value,
            },
        )
        return _build_b3_output(
            operation_id=operation_id,
            trip=updated_trip,
            affected=[
                AffectedEntityAck(
                    entity_type="trip",
                    entity_id=updated_trip.id,
                    scope_id=updated_trip.scope_id,
                    committed_version=updated_trip.version,
                    change_seq=trip_ch.change_seq,
                    deleted_at=None,
                    snapshot=trip_dto,
                )
            ],
            now=now,
            ctx=ctx,
        )

    # 3. trip.complete
    if command_type == SyncCommandType.TRIP_COMPLETE:
        if trip.version != base_version:
            raise _version_conflict(trip, "Trip version does not match the current server version.")
        validate_manual_complete(trip, confirm_complete=bool(canonical["confirm_complete"]))
        updated_trip = await domain_uow.sync.update_trip(
            replace(
                trip,
                status=TripStatus.COMPLETED,
                version=trip.version + 1,
                updated_at=now,
            )
        )
        trip_dto = updated_trip.to_v3_sync_dto()
        trip_ch = await domain_uow.sync.append_sync_change(
            scope_id=updated_trip.scope_id,
            entity_type="trip",
            entity_id=updated_trip.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=updated_trip.version,
            origin_operation_id=operation_id,
            payload_json=trip_dto,
            occurred_at=now,
        )
        await reconcile_trip_lifecycle_outbox(
            domain_uow,
            trip=updated_trip,
            now=now,
            previous_status=trip.status,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="trip.completed",
            target_type="trip",
            target_id=str(updated_trip.id),
            before_version=trip.version,
            after_version=updated_trip.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={
                "command_type": command_type.value,
                "device_id": device_id,
                "new_status": updated_trip.status.value,
                "outcome": "completed",
                "previous_status": trip.status.value,
            },
        )
        return _build_b3_output(
            operation_id=operation_id,
            trip=updated_trip,
            affected=[
                AffectedEntityAck(
                    entity_type="trip",
                    entity_id=updated_trip.id,
                    scope_id=updated_trip.scope_id,
                    committed_version=updated_trip.version,
                    change_seq=trip_ch.change_seq,
                    deleted_at=None,
                    snapshot=trip_dto,
                )
            ],
            now=now,
            ctx=ctx,
        )

    # 4. trip.cancel (preview-backed)
    if command_type == SyncCommandType.TRIP_CANCEL:
        validate_trip_cancel_state(trip)
        # Acquire Trip-before-Plan lock before evaluating fresh impact.
        _ = await domain_uow.itinerary.get_plan_by_trip_id_for_update(trip_id=trip.id)
        fresh_impact, fresh_token, fresh_exp = await build_trip_cancel_preview(
            domain_uow,
            account_id=account_id,
            trip=trip,
            now=now,
            preview_token_signer=preview_token_signer,
            rule_set_version=lifecycle_rule_set_version,
        )
        req_rsv = str(canonical["rule_set_version"])
        req_hash = str(canonical["preview_input_hash"])
        req_tok = cast(str | None, canonical.get("preview_token"))

        repreview_reason = _verify_optional_b3_preview_token(
            preview_token_signer,
            raw_token=req_tok,
            expected_kind="trip_cancel",
            account_id=account_id,
            trip=trip,
            current_rule_set_version=lifecycle_rule_set_version,
            payload_preview_hash=req_hash,
            now=now,
        )
        if repreview_reason is None:
            if req_rsv != lifecycle_rule_set_version:
                repreview_reason = "REPREVIEW_REQUIRED_RULE_SET_UPGRADED"
            elif base_version != trip.version:
                repreview_reason = "REPREVIEW_REQUIRED_STALE_REVISION"
            elif fresh_impact.preview_input_hash != req_hash:
                repreview_reason = "REPREVIEW_REQUIRED_IMPACT_DRIFT"

        if repreview_reason is not None:
            raise AppError(
                code=ErrorCode.REPREVIEW_REQUIRED,
                detail="Trip cancellation impact preview must be refreshed before confirming.",
                extensions={
                    "blocking_reasons": [repreview_reason],
                    "conflict_entity_id": str(trip.id),
                    "conflict_entity_type": "trip",
                    "impact_preview": fresh_impact.to_serialized_dict(
                        preview_token=fresh_token,
                        expires_at_utc=fresh_exp,
                    ),
                    "rule_set_version": lifecycle_rule_set_version,
                    "server_version": trip.version,
                },
            )

        if canonical["confirm_cancel"] is not True:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail="Explicit confirm_cancel=true is required to cancel a trip.",
                validation_issues=(
                    {
                        "field": "body.payload.confirm_cancel",
                        "code": "value_error",
                        "message": "confirm_cancel must be true.",
                    },
                ),
                extensions={"blocking_reasons": ["CONFIRMATION_REQUIRED"]},
            )
        if (
            fresh_impact.requires_hard_booking_acknowledgement
            and canonical["acknowledge_active_hard_bookings"] is not True
        ):
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail=(
                    "Active HardBookings exist on this trip; explicit "
                    "acknowledge_active_hard_bookings=true is required."
                ),
                validation_issues=(
                    {
                        "field": "body.payload.acknowledge_active_hard_bookings",
                        "code": "value_error",
                        "message": "acknowledge_active_hard_bookings must be true.",
                    },
                ),
                extensions={
                    "blocking_reasons": ["CONFIRMATION_REQUIRED", "ACTIVE_HARD_BOOKINGS_PRESENT"],
                    "required_decisions": list(fresh_impact.active_hard_booking_ids),
                },
            )

        updated_trip = await domain_uow.sync.update_trip(
            replace(
                trip,
                status=TripStatus.CANCELLED,
                version=trip.version + 1,
                updated_at=now,
            )
        )
        trip_dto = updated_trip.to_v3_sync_dto()
        trip_ch = await domain_uow.sync.append_sync_change(
            scope_id=updated_trip.scope_id,
            entity_type="trip",
            entity_id=updated_trip.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=updated_trip.version,
            origin_operation_id=operation_id,
            payload_json=trip_dto,
            occurred_at=now,
        )
        await reconcile_trip_lifecycle_outbox(
            domain_uow,
            trip=updated_trip,
            now=now,
            previous_status=trip.status,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="trip.cancelled",
            target_type="trip",
            target_id=str(updated_trip.id),
            before_version=trip.version,
            after_version=updated_trip.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={
                "affected_count": fresh_impact.active_hard_booking_count,
                "command_type": command_type.value,
                "device_id": device_id,
                "new_status": updated_trip.status.value,
                "outcome": "cancelled",
                "previous_status": trip.status.value,
                "rule_set_version": lifecycle_rule_set_version,
            },
        )
        return _build_b3_output(
            operation_id=operation_id,
            trip=updated_trip,
            affected=[
                AffectedEntityAck(
                    entity_type="trip",
                    entity_id=updated_trip.id,
                    scope_id=updated_trip.scope_id,
                    committed_version=updated_trip.version,
                    change_seq=trip_ch.change_seq,
                    deleted_at=None,
                    snapshot=trip_dto,
                )
            ],
            now=now,
            ctx=ctx,
        )

    # 5. trip.archive
    if command_type == SyncCommandType.TRIP_ARCHIVE:
        if trip.version != base_version:
            raise _version_conflict(trip, "Trip version does not match the current server version.")
        prior_terminal = validate_trip_archive(trip)
        updated_trip = await domain_uow.sync.update_trip(
            replace(
                trip,
                status=TripStatus.ARCHIVED,
                previous_status=prior_terminal,
                version=trip.version + 1,
                updated_at=now,
            )
        )
        trip_dto = updated_trip.to_v3_sync_dto()
        trip_ch = await domain_uow.sync.append_sync_change(
            scope_id=updated_trip.scope_id,
            entity_type="trip",
            entity_id=updated_trip.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=updated_trip.version,
            origin_operation_id=operation_id,
            payload_json=trip_dto,
            occurred_at=now,
        )
        await reconcile_trip_lifecycle_outbox(
            domain_uow,
            trip=updated_trip,
            now=now,
            previous_status=prior_terminal,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="trip.archived",
            target_type="trip",
            target_id=str(updated_trip.id),
            before_version=trip.version,
            after_version=updated_trip.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={
                "command_type": command_type.value,
                "device_id": device_id,
                "new_status": updated_trip.status.value,
                "outcome": "archived",
                "previous_status": prior_terminal.value,
            },
        )
        return _build_b3_output(
            operation_id=operation_id,
            trip=updated_trip,
            affected=[
                AffectedEntityAck(
                    entity_type="trip",
                    entity_id=updated_trip.id,
                    scope_id=updated_trip.scope_id,
                    committed_version=updated_trip.version,
                    change_seq=trip_ch.change_seq,
                    deleted_at=None,
                    snapshot=trip_dto,
                )
            ],
            now=now,
            ctx=ctx,
        )

    # 6. trip.update_boundaries (preview-backed)
    if command_type == SyncCommandType.TRIP_UPDATE_BOUNDARIES:
        locked_plan = await domain_uow.itinerary.get_plan_by_trip_id_for_update(trip_id=trip.id)
        provided_fields = set(cast(list[str], canonical["provided_fields"]))
        fresh_bnd, fresh_token, fresh_exp = await build_trip_boundaries_preview(
            domain_uow,
            account_id=account_id,
            trip=trip,
            parsed_bounds=canonical,
            provided_fields=provided_fields,
            now=now,
            preview_token_signer=preview_token_signer,
            tz_provider=tz_provider,
            rule_set_version=lifecycle_rule_set_version,
        )
        req_rsv = str(canonical["rule_set_version"])
        req_hash = str(canonical["preview_input_hash"])
        req_tok = cast(str | None, canonical.get("preview_token"))
        exp_vers = cast(dict[str, int], canonical.get("expected_versions", {}))

        repreview_reason = _verify_optional_b3_preview_token(
            preview_token_signer,
            raw_token=req_tok,
            expected_kind="trip_boundaries",
            account_id=account_id,
            trip=trip,
            current_rule_set_version=lifecycle_rule_set_version,
            payload_preview_hash=req_hash,
            now=now,
        )
        if repreview_reason is None:
            if req_rsv != lifecycle_rule_set_version:
                repreview_reason = "REPREVIEW_REQUIRED_RULE_SET_UPGRADED"
            elif base_version != trip.version or (
                "plan_revision" in exp_vers
                and locked_plan is not None
                and locked_plan.plan_revision != exp_vers["plan_revision"]
            ):
                repreview_reason = "REPREVIEW_REQUIRED_STALE_REVISION"
            elif fresh_bnd.preview_input_hash != req_hash:
                repreview_reason = "REPREVIEW_REQUIRED_IMPACT_DRIFT"

        if repreview_reason is not None:
            raise AppError(
                code=ErrorCode.REPREVIEW_REQUIRED,
                detail="Trip boundaries impact preview must be refreshed before applying.",
                extensions={
                    "blocking_reasons": [repreview_reason],
                    "conflict_entity_id": str(trip.id),
                    "conflict_entity_type": "trip",
                    "impact_preview": fresh_bnd.to_serialized_dict(
                        preview_token=fresh_token,
                        expires_at_utc=fresh_exp,
                    ),
                    "rule_set_version": lifecycle_rule_set_version,
                    "server_version": trip.version,
                },
            )

        if not fresh_bnd.can_apply:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail="Requested trip boundary update violates active trip or HardBooking rules.",
                validation_issues=(
                    {
                        "field": "body.payload",
                        "code": "value_error",
                        "message": "Boundary update blocked by lifecycle or HardBooking invariant.",
                    },
                ),
                extensions={
                    "blocking_reasons": list(fresh_bnd.blocking_reasons),
                    "impact_preview": fresh_bnd.to_serialized_dict(
                        preview_token=fresh_token,
                        expires_at_utc=fresh_exp,
                    ),
                    "required_decisions": list(fresh_bnd.protected_hard_booking_ids),
                },
            )

        confirm_hb = bool(canonical["confirm_hard_booking_impact"])
        if fresh_bnd.requires_hard_booking_confirmation and not confirm_hb:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail=(
                    "Proposed boundaries place HardBookings outside the trip window; "
                    "confirm_hard_booking_impact=true is required to park them in Needs Review."
                ),
                validation_issues=(
                    {
                        "field": "body.payload.confirm_hard_booking_impact",
                        "code": "value_error",
                        "message": "confirm_hard_booking_impact must be true.",
                    },
                ),
                extensions={
                    "blocking_reasons": ["HARD_BOOKING_CONFIRMATION_REQUIRED"],
                    "impact_preview": fresh_bnd.to_serialized_dict(
                        preview_token=fresh_token,
                        expires_at_utc=fresh_exp,
                    ),
                    "required_decisions": list(fresh_bnd.out_of_range_hard_booking_ids),
                },
            )

        prop = fresh_bnd.proposed_boundaries
        updated_trip = await domain_uow.sync.update_trip(
            replace(
                trip,
                start_at_utc=prop.start_at_utc,
                end_at_utc=prop.end_at_utc,
                start_timezone=prop.start_timezone,
                end_timezone=prop.end_timezone,
                version=trip.version + 1,
                updated_at=now,
            )
        )
        trip_dto = updated_trip.to_v3_sync_dto()
        trip_ch = await domain_uow.sync.append_sync_change(
            scope_id=updated_trip.scope_id,
            entity_type="trip",
            entity_id=updated_trip.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=updated_trip.version,
            origin_operation_id=operation_id,
            payload_json=trip_dto,
            occurred_at=now,
        )
        bnd_affected: list[AffectedEntityAck] = [
            AffectedEntityAck(
                entity_type="trip",
                entity_id=updated_trip.id,
                scope_id=updated_trip.scope_id,
                committed_version=updated_trip.version,
                change_seq=trip_ch.change_seq,
                deleted_at=None,
                snapshot=trip_dto,
            )
        ]

        if locked_plan is not None and fresh_bnd.out_of_range_hard_booking_ids and confirm_hb:
            cur_bookings = await domain_uow.itinerary.list_bookings_for_plan(plan_id=locked_plan.id)
            cur_items = await domain_uow.itinerary.list_schedule_items_for_plan(
                plan_id=locked_plan.id
            )
            await _park_out_of_range_hard_bookings_for_boundary_shift(
                domain_uow,
                trip=updated_trip,
                plan=locked_plan,
                bookings=cur_bookings,
                schedule_items=cur_items,
                out_of_range_hb_ids=fresh_bnd.out_of_range_hard_booking_ids,
                operation_id=operation_id,
                now=now,
                affected=bnd_affected,
            )

        await reconcile_trip_lifecycle_outbox(
            domain_uow,
            trip=updated_trip,
            now=now,
            previous_status=trip.status,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="trip.boundaries.updated",
            target_type="trip",
            target_id=str(updated_trip.id),
            before_version=trip.version,
            after_version=updated_trip.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={
                "affected_count": len(fresh_bnd.out_of_range_hard_booking_ids),
                "changed_fields": sorted(provided_fields),
                "command_type": command_type.value,
                "device_id": device_id,
                "lifecycle_effect": fresh_bnd.lifecycle_effect,
                "outcome": "updated",
                "rule_set_version": lifecycle_rule_set_version,
            },
        )
        return _build_b3_output(
            operation_id=operation_id,
            trip=updated_trip,
            affected=bnd_affected,
            now=now,
            ctx=ctx,
        )

    # 7. trip.settings.update
    if command_type == SyncCommandType.TRIP_SETTINGS_UPDATE:
        if trip.status not in {TripStatus.EXPLORING, TripStatus.PLANNING, TripStatus.ACTIVE}:
            raise AppError(
                code=ErrorCode.VALIDATION_ERROR,
                detail=(
                    f"Cannot update warning settings for a trip in '{trip.status.value}' status."
                ),
                validation_issues=(
                    {
                        "field": "body.entity_id",
                        "code": "value_error",
                        "message": "Trip must be EXPLORING, PLANNING, or ACTIVE.",
                    },
                ),
                extensions={"blocking_reasons": ["INVALID_STATE_TRANSITION"]},
            )
        if trip.version != base_version:
            raise _version_conflict(trip, "Trip version does not match the current server version.")
        reset_flag = bool(canonical["reset_to_defaults"])
        patch = {k: canonical[k] for k in _SETTINGS_KEYS if k in canonical}
        next_settings, changed_keys = apply_warning_settings_patch(
            trip.alert_settings,
            patch=patch,
            reset_to_defaults=reset_flag,
        )
        updated_trip = await domain_uow.sync.update_trip(
            replace(
                trip,
                alert_settings=next_settings,
                version=trip.version + 1,
                updated_at=now,
            )
        )
        trip_dto = updated_trip.to_v3_sync_dto()
        trip_ch = await domain_uow.sync.append_sync_change(
            scope_id=updated_trip.scope_id,
            entity_type="trip",
            entity_id=updated_trip.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=updated_trip.version,
            origin_operation_id=operation_id,
            payload_json=trip_dto,
            occurred_at=now,
        )
        # B3-GEN-01: Bumping trips.version replaces any still-valid boundary job cleanly!
        await reconcile_trip_lifecycle_outbox(
            domain_uow,
            trip=updated_trip,
            now=now,
            previous_status=trip.status,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="trip.settings.updated",
            target_type="trip",
            target_id=str(updated_trip.id),
            before_version=trip.version,
            after_version=updated_trip.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={
                "changed_fields": changed_keys,
                "command_type": command_type.value,
                "device_id": device_id,
                "outcome": "updated",
                "reset_to_defaults": reset_flag,
            },
        )
        return _build_b3_output(
            operation_id=operation_id,
            trip=updated_trip,
            affected=[
                AffectedEntityAck(
                    entity_type="trip",
                    entity_id=updated_trip.id,
                    scope_id=updated_trip.scope_id,
                    committed_version=updated_trip.version,
                    change_seq=trip_ch.change_seq,
                    deleted_at=None,
                    snapshot=trip_dto,
                )
            ],
            now=now,
            ctx=ctx,
        )

    raise ValueError(f"Unsupported R1.2-B3 command type: {command_type!r}")


__all__ = [
    "build_trip_boundaries_preview",
    "build_trip_cancel_preview",
    "execute_r1_2_b3_sync_command",
]
