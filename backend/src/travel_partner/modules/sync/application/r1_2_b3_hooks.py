"""Transactional lifecycle, suppression, and restore outbox hooks for R1.2-B3."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from travel_partner.core.outbox_keys import (
    build_lifecycle_dedup_key,
    build_notification_dedup_key,
    is_future_milestone,
)
from travel_partner.core.ports import OutboxMessageInput
from travel_partner.modules.sync.application.ports import SyncUnitOfWork
from travel_partner.modules.sync.application.r1_2_b2_codec import checklist_due_milestone_utc
from travel_partner.modules.trips.domain.entities import Trip, TripStatus, format_utc_iso

TRIP_LIFECYCLE_JOB_TYPE = "trip.lifecycle.transition"
REMINDER_TRIP_CANCELLED_EVENT = "reminder.trip.lifecycle.cancelled"
REMINDER_BOOKING_CHANGED_EVENT = "reminder.booking.changed"
REMINDER_CHECKLIST_SCHEDULED_EVENT = "reminder.checklist.scheduled"


def trip_lifecycle_dedup_prefix(trip_id: UUID) -> str:
    return f"trip.lifecycle:{trip_id}:"


async def cancel_plan_tzdb_outbox(
    domain_uow: SyncUnitOfWork,
    *,
    plan_id: UUID,
) -> int:
    """Cancel pending deferred tzdb audit review intents for a superseded or terminal plan."""
    return await domain_uow.cancel_pending_outbox(
        aggregate_type="trip_plan",
        aggregate_id=str(plan_id),
        dedup_prefix=f"tzdb.audit:{plan_id}:",
    )


async def suppress_trip_outbox_intents(
    domain_uow: SyncUnitOfWork,
    *,
    trip: Trip,
    now: datetime,
    reason: str,
    emit_stop_intent: bool = True,
    request_id: str | None = None,
    correlation_id: str | None = None,
    operation_id: str | None = None,
) -> int:
    """Cancel all pending lifecycle, booking, checklist, and tzdb intents scoped to one trip."""
    cancelled = await domain_uow.cancel_pending_outbox(
        aggregate_type="trip",
        aggregate_id=str(trip.id),
    )

    plan = await domain_uow.itinerary.get_plan_by_trip_id(trip_id=trip.id)
    if plan is not None:
        cancelled += await cancel_plan_tzdb_outbox(domain_uow, plan_id=plan.id)
        bookings = await domain_uow.itinerary.list_bookings_for_plan(plan_id=plan.id)
        for bk in bookings:
            cancelled += await domain_uow.cancel_pending_outbox(
                aggregate_type="booking",
                aggregate_id=str(bk.id),
            )

    checklists = await domain_uow.execution.list_checklist_items_for_trip(trip_id=trip.id)
    for cl in checklists:
        cancelled += await domain_uow.cancel_pending_outbox(
            aggregate_type="checklist_item",
            aggregate_id=str(cl.id),
        )

    if emit_stop_intent:
        stop_key = build_notification_dedup_key(
            channel="local_hook",
            recipient_account_id=str(trip.owner_account_id),
            source_entity_type="trip",
            source_entity_id=str(trip.id),
            milestone_kind="terminal_stop",
            occurrence_utc=now,
            schedule_generation=trip.version,
        )
        await domain_uow.enqueue_outbox(
            OutboxMessageInput(
                aggregate_type="trip",
                aggregate_id=str(trip.id),
                event_type=REMINDER_TRIP_CANCELLED_EVENT,
                dedup_key=stop_key,
                payload={
                    "reason": reason,
                    "schedule_generation": trip.version,
                    "status": trip.status.value,
                    "trip_id": str(trip.id),
                },
                available_at=now,
                request_id=request_id,
                correlation_id=correlation_id,
                operation_id=operation_id,
            )
        )
    return cancelled


async def reconcile_trip_lifecycle_outbox(
    domain_uow: SyncUnitOfWork,
    *,
    trip: Trip,
    now: datetime,
    previous_status: TripStatus | None = None,
    request_id: str | None = None,
    correlation_id: str | None = None,
    operation_id: str | None = None,
) -> str | None:
    """Atomically supersede prior lifecycle intents and enqueue the valid replacement for `trip`.

    Uses `trips.version` as the single durable monotonic generation authority so:
    - A:gen1 -> B:gen2 -> A:gen3 never collides on dedup_key;
    - Unrelated metadata/settings updates replace valid boundary jobs cleanly at the new version;
    - Terminal/archived/deleted trips suppress all pending trip-scoped reminder work atomically.
    """
    now_utc = now.astimezone(UTC)
    await domain_uow.cancel_pending_outbox(
        aggregate_type="trip",
        aggregate_id=str(trip.id),
        dedup_prefix=trip_lifecycle_dedup_prefix(trip.id),
    )

    if trip.deleted_at is not None or trip.status in {
        TripStatus.COMPLETED,
        TripStatus.CANCELLED,
        TripStatus.ARCHIVED,
    }:
        emit_stop = trip.deleted_at is not None or previous_status in {
            TripStatus.PLANNING,
            TripStatus.ACTIVE,
        }
        await suppress_trip_outbox_intents(
            domain_uow,
            trip=trip,
            now=now_utc,
            reason="trip_deleted" if trip.deleted_at is not None else trip.status.value.lower(),
            emit_stop_intent=emit_stop,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
        )
        return None

    if trip.status == TripStatus.EXPLORING:
        return None

    target_status: str | None = None
    boundary_utc: datetime | None = None
    if trip.status == TripStatus.PLANNING:
        if trip.start_at_utc is None:
            return None
        start_utc = trip.start_at_utc.astimezone(UTC)
        end_utc = trip.end_at_utc.astimezone(UTC) if trip.end_at_utc is not None else None
        if end_utc is not None and end_utc <= now_utc:
            target_status = "COMPLETED"
            boundary_utc = end_utc
        else:
            target_status = "ACTIVE"
            boundary_utc = start_utc
    elif trip.status == TripStatus.ACTIVE:
        if trip.end_at_utc is None:
            return None
        target_status = "COMPLETED"
        boundary_utc = trip.end_at_utc.astimezone(UTC)

    if target_status is None or boundary_utc is None:
        return None

    dedup_key = build_lifecycle_dedup_key(
        trip_id=trip.id,
        target_status=target_status,
        boundary_utc=boundary_utc,
        schedule_generation=trip.version,
    )
    available_at = boundary_utc if boundary_utc > now_utc else now_utc
    payload: dict[str, object] = {
        "boundary_utc": format_utc_iso(boundary_utc),
        "expected_version": trip.version,
        "schedule_generation": trip.version,
        "target_status": target_status,
        "trip_id": str(trip.id),
    }
    if trip.end_at_utc is not None:
        payload["end_at_utc"] = format_utc_iso(trip.end_at_utc)

    await domain_uow.enqueue_outbox(
        OutboxMessageInput(
            aggregate_type="trip",
            aggregate_id=str(trip.id),
            event_type=TRIP_LIFECYCLE_JOB_TYPE,
            dedup_key=dedup_key,
            payload=payload,
            available_at=available_at,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
        )
    )
    return dedup_key


async def schedule_future_restored_trip_reminders(
    domain_uow: SyncUnitOfWork,
    *,
    trip: Trip,
    now: datetime,
    request_id: str | None = None,
    correlation_id: str | None = None,
    operation_id: str | None = None,
) -> int:
    """On TRASH restore of a PLANNING/ACTIVE trip, schedule strictly future (> now) reminders."""
    if trip.deleted_at is not None or trip.status not in {TripStatus.PLANNING, TripStatus.ACTIVE}:
        return 0
    now_utc = now.astimezone(UTC)
    scheduled = 0

    plan = await domain_uow.itinerary.get_plan_by_trip_id(trip_id=trip.id)
    if plan is not None:
        bookings = await domain_uow.itinerary.list_bookings_for_plan(plan_id=plan.id)
        for bk in bookings:
            if bk.deleted_at is not None or bk.status != "ACTIVE":
                continue
            # Clear any stale pending intents for this booking before emitting the restored
            # generation in the disjoint `local_hook_restore` channel keyed by monotonic
            # `trip.version`, so ordinary child-version updates in `local_hook` can never
            # collide with historical restored-reminder dedup keys (B3-F1).
            await domain_uow.cancel_pending_outbox(
                aggregate_type="booking",
                aggregate_id=str(bk.id),
            )
            milestones: list[tuple[str, datetime]] = []
            if bk.free_cancellation_deadline_utc is not None:
                milestones.append(("free_cancel_deadline", bk.free_cancellation_deadline_utc))
            if bk.start_utc is not None:
                milestones.append(("booking_start", bk.start_utc))
            for kind, m_dt in milestones:
                if not is_future_milestone(m_dt, now=now_utc):
                    continue
                dedup_key = build_notification_dedup_key(
                    channel="local_hook_restore",
                    recipient_account_id=str(trip.owner_account_id),
                    source_entity_type="booking",
                    source_entity_id=str(bk.id),
                    milestone_kind=kind,
                    occurrence_utc=m_dt,
                    schedule_generation=trip.version,
                )
                await domain_uow.enqueue_outbox(
                    OutboxMessageInput(
                        aggregate_type="booking",
                        aggregate_id=str(bk.id),
                        event_type=REMINDER_BOOKING_CHANGED_EVENT,
                        dedup_key=dedup_key,
                        payload={
                            "booking_id": str(bk.id),
                            "generation_authority": "trip_restore_version",
                            "milestone_kind": kind,
                            "occurrence_utc": format_utc_iso(m_dt),
                            "schedule_generation": trip.version,
                            "source_version": bk.version,
                            "trip_id": str(trip.id),
                            "trip_version": trip.version,
                        },
                        available_at=now_utc,
                        request_id=request_id,
                        correlation_id=correlation_id,
                        operation_id=operation_id,
                    )
                )
                scheduled += 1

    checklists = await domain_uow.execution.list_checklist_items_for_trip(trip_id=trip.id)
    for cl in checklists:
        if (
            cl.deleted_at is not None
            or cl.status not in {"NOT_STARTED", "IN_PROGRESS"}
            or cl.due_date is None
        ):
            continue
        await domain_uow.cancel_pending_outbox(
            aggregate_type="checklist_item",
            aggregate_id=str(cl.id),
        )
        m_dt = checklist_due_milestone_utc(cl.due_date)
        if not is_future_milestone(m_dt, now=now_utc):
            continue
        dedup_key = build_notification_dedup_key(
            channel="local_hook_restore",
            recipient_account_id=str(trip.owner_account_id),
            source_entity_type="checklist_item",
            source_entity_id=str(cl.id),
            milestone_kind="due_date",
            occurrence_utc=m_dt,
            schedule_generation=trip.version,
        )
        await domain_uow.enqueue_outbox(
            OutboxMessageInput(
                aggregate_type="checklist_item",
                aggregate_id=str(cl.id),
                event_type=REMINDER_CHECKLIST_SCHEDULED_EVENT,
                dedup_key=dedup_key,
                payload={
                    "checklist_item_id": str(cl.id),
                    "generation_authority": "trip_restore_version",
                    "milestone_kind": "due_date",
                    "occurrence_utc": format_utc_iso(m_dt),
                    "schedule_generation": trip.version,
                    "source_version": cl.version,
                    "trip_id": str(trip.id),
                    "trip_version": trip.version,
                },
                available_at=now_utc,
                request_id=request_id,
                correlation_id=correlation_id,
                operation_id=operation_id,
            )
        )
        scheduled += 1

    return scheduled


__all__ = [
    "REMINDER_BOOKING_CHANGED_EVENT",
    "REMINDER_CHECKLIST_SCHEDULED_EVENT",
    "REMINDER_TRIP_CANCELLED_EVENT",
    "TRIP_LIFECYCLE_JOB_TYPE",
    "cancel_plan_tzdb_outbox",
    "reconcile_trip_lifecycle_outbox",
    "schedule_future_restored_trip_reminders",
    "suppress_trip_outbox_intents",
    "trip_lifecycle_dedup_prefix",
]
