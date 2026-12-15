"""Production R1.2-B3 worker handlers composed under least-privilege Candidate 1 `tp_worker`."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal, cast
from uuid import UUID

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from travel_partner.bootstrap.config import WorkerSettings
from travel_partner.core.auth import ActorType, derive_system_actor_key
from travel_partner.core.clock import Clock
from travel_partner.core.outbox_keys import (
    build_lifecycle_dedup_key,
    build_notification_dedup_key,
    format_utc_iso_canonical,
)
from travel_partner.core.ports import (
    AuditEventInput,
    JobContext,
    OutboxMessageInput,
    PermanentJobError,
)
from travel_partner.modules.itinerary.domain.temporal import (
    DEFAULT_TZ_PROVIDER,
    AmbiguousPolicy,
    FixedInstantEvent,
    FixedLocalEvent,
    ScheduledTimelineEvent,
    TzdbAuditFinding,
    TzProvider,
    audit_tzdb_upgrade,
)
from travel_partner.platform.audit import AuditWriter
from travel_partner.platform.models import TzdbAuditCheckpointModel
from travel_partner.platform.observability import log_event
from travel_partner.platform.outbox import (
    JobHandlerRegistry,
    OutboxWriter,
    enqueue_job_in_session,
)
from travel_partner.platform.uow import DbActorContext, SqlAlchemyUnitOfWork
from travel_partner.platform.worker_db import (
    TripLifecycleTransitionResult,
    apply_trip_lifecycle_transition,
    compact_sync_changes,
    discover_due_trip_transitions,
    list_plans_for_tzdb_audit,
    purge_expired_operational_records,
)

JOB_TRIP_LIFECYCLE_TRANSITION = "trip.lifecycle.transition"
JOB_TRIP_LIFECYCLE_CATCHUP_SWEEP = "trip.lifecycle.catchup_sweep"
JOB_SYNC_CHANGES_COMPACT = "sync.changes.compact"
JOB_TEMPORAL_TZDB_UPGRADE_AUDIT = "temporal.tzdb_upgrade_audit"
JOB_RETENTION_PURGE_OPERATIONAL = "retention.purge_expired_operational_records"

PRODUCTION_WORKER_JOB_TYPES: frozenset[str] = frozenset(
    {
        JOB_TRIP_LIFECYCLE_TRANSITION,
        JOB_TRIP_LIFECYCLE_CATCHUP_SWEEP,
        JOB_SYNC_CHANGES_COMPACT,
        JOB_TEMPORAL_TZDB_UPGRADE_AUDIT,
        JOB_RETENTION_PURGE_OPERATIONAL,
    }
)

_REMINDER_TRIP_CANCELLED_EVENT = "reminder.trip.lifecycle.cancelled"
_TZDB_REVIEW_REQUIRED_EVENT = "temporal.tzdb_upgrade.review_required"

_LOGGER = logging.getLogger("travel_partner.worker.handlers")


def _parse_strict_positive_int(raw: Any, field: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise PermanentJobError(
            error_code="INVALID_PAYLOAD",
            safe_summary=f"{field} must be a positive integer.",
        )
    return int(raw)


def _parse_uuid(raw: Any, field: str) -> UUID:
    if not isinstance(raw, str) or not raw.strip():
        raise PermanentJobError(
            error_code="INVALID_PAYLOAD",
            safe_summary=f"{field} must be a valid UUID string.",
        )
    try:
        return UUID(raw.strip())
    except ValueError as exc:
        raise PermanentJobError(
            error_code="INVALID_PAYLOAD",
            safe_summary=f"{field} must be a valid UUID string.",
        ) from exc


def _parse_iso_utc(raw: str) -> datetime:
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _parse_iso_time(raw: str) -> time:
    cleaned = raw.strip()
    if len(cleaned) == 5:
        cleaned = f"{cleaned}:00"
    parsed = time.fromisoformat(cleaned)
    if parsed.tzinfo is not None:
        parsed = parsed.replace(tzinfo=None)
    return parsed


def _reconstruct_events_for_tzdb_audit(
    raw_events: tuple[dict[str, Any], ...],
) -> tuple[ScheduledTimelineEvent, ...]:
    """Reconstruct pure temporal events from narrow DB JSON without copying user titles/PII."""
    events: list[ScheduledTimelineEvent] = []
    for item in raw_events:
        basis = item.get("time_basis")
        if basis not in ("FIXED_LOCAL", "FIXED_INSTANT"):
            continue
        event_id = item.get("item_id")
        local_date_raw = item.get("local_date")
        local_time_raw = item.get("local_time")
        iana_tz = item.get("iana_timezone")
        utc_raw = item.get("utc_instant")
        offset_raw = item.get("offset_at_confirmation_seconds")
        tzdb_ver = item.get("tzdb_version")
        if (
            not isinstance(event_id, str)
            or not event_id.strip()
            or not isinstance(local_date_raw, str)
            or not isinstance(local_time_raw, str)
            or not isinstance(iana_tz, str)
            or not isinstance(utc_raw, str)
            or isinstance(offset_raw, bool)
            or not isinstance(offset_raw, int)
            or not isinstance(tzdb_ver, str)
            or not tzdb_ver.strip()
        ):
            continue
        try:
            ev_date = date.fromisoformat(local_date_raw.strip())
            ev_time = _parse_iso_time(local_time_raw)
            ev_utc = _parse_iso_utc(utc_raw)
        except ValueError:
            continue
        is_hb = bool(item.get("is_hard_booking", False))
        if basis == "FIXED_INSTANT":
            events.append(
                FixedInstantEvent(
                    event_id=event_id.strip(),
                    title="",
                    utc_instant=ev_utc,
                    iana_timezone=iana_tz.strip(),
                    original_local_date=ev_date,
                    original_local_time=ev_time,
                    offset_at_confirmation_seconds=offset_raw,
                    tzdb_version=tzdb_ver.strip(),
                    is_hard_booking=is_hb,
                )
            )
        else:
            raw_dis = item.get("disambiguation")
            dis: AmbiguousPolicy = (
                cast(AmbiguousPolicy, raw_dis)
                if raw_dis in ("EARLIER", "LATER", "REJECT")
                else "EARLIER"
            )
            raw_fold = item.get("fold")
            fold_val: Literal[0, 1] = 1 if raw_fold == 1 else 0
            raw_dur = item.get("duration_minutes")
            dur = (
                raw_dur
                if (not isinstance(raw_dur, bool) and isinstance(raw_dur, int) and raw_dur > 0)
                else 60
            )
            events.append(
                FixedLocalEvent(
                    event_id=event_id.strip(),
                    title="",
                    local_date=ev_date,
                    local_time=ev_time,
                    iana_timezone=iana_tz.strip(),
                    disambiguation=dis,
                    fold=fold_val,
                    offset_at_confirmation_seconds=offset_raw,
                    derived_utc_instant=ev_utc,
                    tzdb_version=tzdb_ver.strip(),
                    duration_minutes=dur,
                    is_hard_booking=is_hb,
                )
            )
    return tuple(events)


async def _emit_post_transition_outbox(
    session: AsyncSession,
    *,
    outbox_writer: OutboxWriter,
    trip_id: UUID,
    transition: TripLifecycleTransitionResult,
    now: datetime,
    request_id: str | None = None,
    correlation_id: str | None = None,
    operation_id: str | None = None,
) -> None:
    """Atomically schedule follow-up COMPLETED intent or suppress terminal work inside same UoW."""
    if not transition.applied or transition.new_version is None:
        return
    new_version = transition.new_version
    if transition.new_status == "ACTIVE":
        await outbox_writer.cancel_pending_for_aggregate(
            session,
            aggregate_type="trip",
            aggregate_id=str(trip_id),
            dedup_prefix=f"trip.lifecycle:{trip_id}:",
        )
        if transition.next_end_at_utc is not None:
            end_utc = transition.next_end_at_utc.astimezone(UTC)
            dedup_key = build_lifecycle_dedup_key(
                trip_id=trip_id,
                target_status="COMPLETED",
                boundary_utc=end_utc,
                schedule_generation=new_version,
            )
            available_at = end_utc if end_utc > now else now
            await outbox_writer.enqueue(
                session,
                OutboxMessageInput(
                    aggregate_type="trip",
                    aggregate_id=str(trip_id),
                    event_type=JOB_TRIP_LIFECYCLE_TRANSITION,
                    dedup_key=dedup_key,
                    payload={
                        "boundary_utc": format_utc_iso_canonical(end_utc),
                        "end_at_utc": format_utc_iso_canonical(end_utc),
                        "expected_version": new_version,
                        "schedule_generation": new_version,
                        "target_status": "COMPLETED",
                        "trip_id": str(trip_id),
                    },
                    available_at=available_at,
                    request_id=request_id,
                    correlation_id=correlation_id,
                    operation_id=operation_id,
                ),
            )
    elif transition.new_status == "COMPLETED":
        await outbox_writer.cancel_pending_for_trip(session, trip_id=trip_id)
        stop_key = build_notification_dedup_key(
            channel="local_hook",
            recipient_account_id="sys",
            source_entity_type="trip",
            source_entity_id=str(trip_id),
            milestone_kind="terminal_stop",
            occurrence_utc=now,
            schedule_generation=new_version,
        )
        await outbox_writer.enqueue(
            session,
            OutboxMessageInput(
                aggregate_type="trip",
                aggregate_id=str(trip_id),
                event_type=_REMINDER_TRIP_CANCELLED_EVENT,
                dedup_key=stop_key,
                payload={
                    "reason": "completed",
                    "schedule_generation": new_version,
                    "status": "COMPLETED",
                    "trip_id": str(trip_id),
                },
                available_at=now,
                request_id=request_id,
                correlation_id=correlation_id,
                operation_id=operation_id,
            ),
        )


def register_production_worker_handlers(
    registry: JobHandlerRegistry,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    clock: Clock,
    settings: WorkerSettings,
    tz_provider: TzProvider = DEFAULT_TZ_PROVIDER,
) -> None:
    """Register all five production R1.2-B3 handlers on `registry` before schedule enablement."""
    outbox_writer = OutboxWriter(clock)
    audit_writer = AuditWriter(clock)

    async def handle_trip_lifecycle_transition(ctx: JobContext) -> None:
        trip_id = _parse_uuid(ctx.payload.get("trip_id"), "payload.trip_id")
        expected_version = _parse_strict_positive_int(
            ctx.payload.get("expected_version"),
            "payload.expected_version",
        )
        raw_target = ctx.payload.get("target_status")
        if raw_target not in ("ACTIVE", "COMPLETED"):
            raise PermanentJobError(
                error_code="INVALID_PAYLOAD",
                safe_summary="payload.target_status must be 'ACTIVE' or 'COMPLETED'.",
            )
        target_status: Literal["ACTIVE", "COMPLETED"] = cast(
            Literal["ACTIVE", "COMPLETED"], raw_target
        )
        now = clock.now().astimezone(UTC)
        actor_id = "sys:trip_lifecycle_worker"
        origin_op_id = f"sys:trip.lifecycle:{trip_id}:{target_status}:v{expected_version + 1}"

        async with SqlAlchemyUnitOfWork(
            session_factory,
            actor_context=DbActorContext.system("trip_lifecycle_worker"),
        ) as uow:
            res = await apply_trip_lifecycle_transition(
                uow.session,
                trip_id=trip_id,
                expected_version=expected_version,
                new_status=target_status,
                origin_operation_id=origin_op_id,
                now=now,
                actor_id=actor_id,
            )
            # If PLANNING -> ACTIVE was blocked because end_at_utc already elapsed, attempt direct
            # PLANNING -> COMPLETED under the same version lock (stale/non-due still no-ops!).
            if not res.applied and target_status == "ACTIVE":
                comp_op_id = f"sys:trip.lifecycle:{trip_id}:COMPLETED:v{expected_version + 1}"
                res = await apply_trip_lifecycle_transition(
                    uow.session,
                    trip_id=trip_id,
                    expected_version=expected_version,
                    new_status="COMPLETED",
                    origin_operation_id=comp_op_id,
                    now=now,
                    actor_id=actor_id,
                )
                if res.applied:
                    origin_op_id = comp_op_id

            await _emit_post_transition_outbox(
                uow.session,
                outbox_writer=outbox_writer,
                trip_id=trip_id,
                transition=res,
                now=now,
                request_id=ctx.request_id,
                correlation_id=ctx.correlation_id,
                operation_id=origin_op_id,
            )
            await uow.commit()

        log_event(
            _LOGGER,
            logging.INFO,
            "worker.trip_lifecycle.transition_handled",
            job_type=JOB_TRIP_LIFECYCLE_TRANSITION,
            outcome="applied" if res.applied else "noop",
            new_status=res.new_status,
        )

    async def handle_trip_lifecycle_catchup_sweep(ctx: JobContext) -> None:
        page_limit = settings.worker_catchup_page_limit
        max_pages = settings.worker_catchup_max_pages
        actor_id = "sys:trip_lifecycle_catchup"
        total_applied = 0
        pages_processed = 0

        for _ in range(max_pages):
            now = clock.now().astimezone(UTC)
            applied_in_page = 0
            async with SqlAlchemyUnitOfWork(
                session_factory,
                actor_context=DbActorContext.system("trip_lifecycle_catchup"),
            ) as uow:
                discovery = await discover_due_trip_transitions(
                    uow.session,
                    now=now,
                    limit=page_limit,
                )
                if not discovery.items:
                    await uow.commit()
                    break

                for item in discovery.items:
                    if item.status == "ACTIVE" or (
                        item.end_at_utc is not None and item.end_at_utc.astimezone(UTC) <= now
                    ):
                        target: Literal["ACTIVE", "COMPLETED"] = "COMPLETED"
                    else:
                        target = "ACTIVE"
                    op_id = f"sys:trip.lifecycle:{item.trip_id}:{target}:v{item.version + 1}"
                    res = await apply_trip_lifecycle_transition(
                        uow.session,
                        trip_id=item.trip_id,
                        expected_version=item.version,
                        new_status=target,
                        origin_operation_id=op_id,
                        now=now,
                        actor_id=actor_id,
                    )
                    if res.applied:
                        applied_in_page += 1
                        total_applied += 1
                        await _emit_post_transition_outbox(
                            uow.session,
                            outbox_writer=outbox_writer,
                            trip_id=item.trip_id,
                            transition=res,
                            now=now,
                            request_id=ctx.request_id,
                            correlation_id=ctx.correlation_id,
                            operation_id=op_id,
                        )
                await uow.commit()

            pages_processed += 1
            if applied_in_page == 0 or len(discovery.items) < page_limit:
                break

        # Enqueue bounded continuation if >max_pages*page_limit overdue trips still remain.
        if pages_processed >= max_pages and total_applied > 0:
            now = clock.now().astimezone(UTC)
            async with SqlAlchemyUnitOfWork(
                session_factory,
                actor_context=DbActorContext.system("trip_lifecycle_catchup"),
            ) as uow:
                rem = await discover_due_trip_transitions(uow.session, now=now, limit=0)
                if rem.total_overdue_count > 0:
                    cont_key = (
                        f"schedule:{JOB_TRIP_LIFECYCLE_CATCHUP_SWEEP}:cont:"
                        f"{format_utc_iso_canonical(now)}:{rem.total_overdue_count}"
                    )[:255]
                    await enqueue_job_in_session(
                        uow.session,
                        job_type=JOB_TRIP_LIFECYCLE_CATCHUP_SWEEP,
                        dedup_key=cont_key,
                        payload={
                            "continuation": True,
                            "schedule_key": JOB_TRIP_LIFECYCLE_CATCHUP_SWEEP,
                        },
                        available_at=now,
                        now=now,
                        max_attempts=settings.worker_max_attempts,
                        request_id=ctx.request_id,
                        correlation_id=ctx.correlation_id,
                    )
                await uow.commit()

        log_event(
            _LOGGER,
            logging.INFO,
            "worker.trip_lifecycle.catchup_completed",
            job_type=JOB_TRIP_LIFECYCLE_CATCHUP_SWEEP,
            applied_count=total_applied,
            pages_processed=pages_processed,
            outcome="applied" if total_applied > 0 else "noop",
        )

    async def handle_sync_changes_compact(ctx: JobContext) -> None:
        now = clock.now().astimezone(UTC)
        raw_days = ctx.payload.get("retention_days")
        if raw_days is not None:
            retention_days = _parse_strict_positive_int(raw_days, "payload.retention_days")
        else:
            retention_days = settings.worker_sync_retention_days
        cutoff = now - timedelta(days=retention_days)

        async with SqlAlchemyUnitOfWork(
            session_factory,
            actor_context=DbActorContext.system("worker_sync_compactor"),
        ) as uow:
            compacted = await compact_sync_changes(uow.session, retention_cutoff=cutoff)
            await audit_writer.record(
                uow.session,
                AuditEventInput(
                    actor_id=derive_system_actor_key("worker_sync_compactor"),
                    actor_type=ActorType.SYSTEM,
                    action="worker.sync_changes.compacted",
                    target_type="sync_compaction_state",
                    target_id="global",
                    request_id=ctx.request_id,
                    correlation_id=ctx.correlation_id,
                    operation_id=f"sys:sync.compact:{format_utc_iso_canonical(now)}",
                    metadata={
                        "affected_count": compacted.compacted_rows,
                        "outcome": "compacted" if compacted.compacted_rows > 0 else "noop",
                        "schedule_key": JOB_SYNC_CHANGES_COMPACT,
                    },
                ),
            )
            await uow.commit()

        log_event(
            _LOGGER,
            logging.INFO,
            "worker.sync_changes.compacted",
            job_type=JOB_SYNC_CHANGES_COMPACT,
            compacted_rows=compacted.compacted_rows,
            outcome="compacted" if compacted.compacted_rows > 0 else "noop",
        )

    async def handle_temporal_tzdb_upgrade_audit(ctx: JobContext) -> None:
        raw_tz_ver = ctx.payload.get("current_tzdb_version")
        if isinstance(raw_tz_ver, str) and raw_tz_ver.strip():
            current_tzdb_version = raw_tz_ver.strip()
        elif settings.worker_tzdb_version_override is not None:
            current_tzdb_version = settings.worker_tzdb_version_override
        else:
            current_tzdb_version = tz_provider.tzdb_version

        page_limit = settings.worker_tzdb_page_limit
        max_pages = settings.worker_tzdb_max_pages
        total_audited = 0
        total_findings = 0
        total_superseded = 0
        pages_processed = 0

        for _ in range(max_pages):
            # Step 1: Read narrow non-PII page of unaudited active/planning plans.
            async with SqlAlchemyUnitOfWork(
                session_factory,
                actor_context=DbActorContext.system("worker_tzdb_audit"),
            ) as uow:
                candidates = await list_plans_for_tzdb_audit(
                    uow.session,
                    current_tzdb_version=current_tzdb_version,
                    limit=page_limit,
                )
                await uow.commit()

            if not candidates:
                break

            # Step 2: Run pure non-destructive audit outside DB transactions.
            findings_by_key: dict[tuple[UUID, int], tuple[TzdbAuditFinding, ...]] = {}
            for cand in candidates:
                events = _reconstruct_events_for_tzdb_audit(cand.materialized_events_json)
                findings_by_key[(cand.plan_id, cand.plan_revision)] = audit_tzdb_upgrade(
                    events,
                    new_tz_provider=tz_provider,
                )

            # Step 3: Re-verify current plan_revision inside short commit UoW, insert durable
            # checkpoint (covering both NO_FINDINGS and FINDINGS_RECORDED), emit deferred R1.3
            # review intents and safe audit entries without mutating source trip_plans.
            now = clock.now().astimezone(UTC)
            checkpointed_in_page = 0
            superseded_in_page = 0
            recheck_limit = min(200, max(page_limit, len(candidates) * 2))
            async with SqlAlchemyUnitOfWork(
                session_factory,
                actor_context=DbActorContext.system("worker_tzdb_audit"),
            ) as uow:
                fresh_candidates = await list_plans_for_tzdb_audit(
                    uow.session,
                    current_tzdb_version=current_tzdb_version,
                    limit=recheck_limit,
                )
                fresh_keys = {(c.plan_id, c.plan_revision) for c in fresh_candidates}

                for cand in candidates:
                    key = (cand.plan_id, cand.plan_revision)
                    if key not in fresh_keys:
                        # Plan was superseded, deleted/terminalized, or already audited concurrently
                        superseded_in_page += 1
                        total_superseded += 1
                        continue
                    findings = findings_by_key[key]
                    outcome_label = "FINDINGS_RECORDED" if findings else "NO_FINDINGS"
                    inserted_plan_id = (
                        await uow.session.execute(
                            pg_insert(TzdbAuditCheckpointModel)
                            .values(
                                plan_id=cand.plan_id,
                                trip_id=cand.trip_id,
                                plan_revision=cand.plan_revision,
                                audited_tzdb_version=current_tzdb_version,
                                outcome=outcome_label,
                                finding_count=len(findings),
                                audited_at=now,
                            )
                            .on_conflict_do_nothing(
                                index_elements=[
                                    TzdbAuditCheckpointModel.plan_id,
                                    TzdbAuditCheckpointModel.plan_revision,
                                    TzdbAuditCheckpointModel.audited_tzdb_version,
                                ]
                            )
                            .returning(TzdbAuditCheckpointModel.plan_id)
                        )
                    ).scalar_one_or_none()
                    if inserted_plan_id is None:
                        continue

                    checkpointed_in_page += 1
                    total_audited += 1
                    total_findings += len(findings)

                    op_id = (
                        f"sys:tzdb.audit:{cand.plan_id}:rev{cand.plan_revision}:"
                        f"{current_tzdb_version}"
                    )
                    for finding in findings:
                        time_basis = (
                            "FIXED_INSTANT"
                            if finding.kind == "FIXED_INSTANT_LOCAL_DISPLAY_SHIFT"
                            else "FIXED_LOCAL"
                        )
                        dedup_key = (
                            f"tzdb.audit:{cand.plan_id}:rev{cand.plan_revision}:"
                            f"{current_tzdb_version}:{time_basis}:{finding.event_id}"
                        )[:255]
                        await outbox_writer.enqueue(
                            uow.session,
                            OutboxMessageInput(
                                aggregate_type="trip_plan",
                                aggregate_id=str(cand.plan_id),
                                event_type=_TZDB_REVIEW_REQUIRED_EVENT,
                                dedup_key=dedup_key,
                                payload={
                                    "event_id": finding.event_id,
                                    "finding_kind": finding.kind,
                                    "new_offset_seconds": finding.new_offset_seconds,
                                    "new_tzdb_version": finding.new_tzdb_version,
                                    "new_utc_instant": (
                                        format_utc_iso_canonical(finding.new_utc_instant)
                                        if finding.new_utc_instant is not None
                                        else None
                                    ),
                                    "old_offset_seconds": finding.old_offset_seconds,
                                    "old_tzdb_version": finding.old_tzdb_version,
                                    "old_utc_instant": format_utc_iso_canonical(
                                        finding.old_utc_instant
                                    ),
                                    "plan_id": str(cand.plan_id),
                                    "plan_revision": cand.plan_revision,
                                    "reminder_reschedule_required": (
                                        finding.reminder_reschedule_required
                                    ),
                                    "time_basis": time_basis,
                                    "trip_id": str(cand.trip_id),
                                    "user_review_required": finding.user_review_required,
                                },
                                available_at=now,
                                request_id=ctx.request_id,
                                correlation_id=ctx.correlation_id,
                                operation_id=op_id,
                            ),
                        )

                    await audit_writer.record(
                        uow.session,
                        AuditEventInput(
                            actor_id=derive_system_actor_key("worker_tzdb_audit"),
                            actor_type=ActorType.SYSTEM,
                            action="worker.temporal.tzdb_audit_completed",
                            target_type="trip_plan",
                            target_id=str(cand.plan_id),
                            after_version=cand.plan_revision,
                            request_id=ctx.request_id,
                            correlation_id=ctx.correlation_id,
                            operation_id=op_id,
                            metadata={
                                "finding_count": len(findings),
                                "outcome": "findings_recorded" if findings else "no_findings",
                                "schedule_key": JOB_TEMPORAL_TZDB_UPGRADE_AUDIT,
                                "tzdb_version": current_tzdb_version,
                            },
                        ),
                    )
                await uow.commit()

            pages_processed += 1
            if (checkpointed_in_page == 0 and superseded_in_page == 0) or (
                len(candidates) < page_limit and superseded_in_page == 0
            ):
                break

        # Enqueue bounded continuation if unaudited plans remain after max_pages.
        if pages_processed >= max_pages and (total_audited > 0 or total_superseded > 0):
            now = clock.now().astimezone(UTC)
            async with SqlAlchemyUnitOfWork(
                session_factory,
                actor_context=DbActorContext.system("worker_tzdb_audit"),
            ) as uow:
                more = await list_plans_for_tzdb_audit(
                    uow.session,
                    current_tzdb_version=current_tzdb_version,
                    limit=1,
                )
                if more:
                    cont_key = (
                        f"schedule:{JOB_TEMPORAL_TZDB_UPGRADE_AUDIT}:cont:"
                        f"{current_tzdb_version}:{more[0].plan_id}:rev{more[0].plan_revision}"
                    )[:255]
                    await enqueue_job_in_session(
                        uow.session,
                        job_type=JOB_TEMPORAL_TZDB_UPGRADE_AUDIT,
                        dedup_key=cont_key,
                        payload={
                            "continuation": True,
                            "current_tzdb_version": current_tzdb_version,
                            "schedule_key": JOB_TEMPORAL_TZDB_UPGRADE_AUDIT,
                        },
                        available_at=now,
                        now=now,
                        max_attempts=settings.worker_max_attempts,
                        request_id=ctx.request_id,
                        correlation_id=ctx.correlation_id,
                    )
                await uow.commit()

        log_event(
            _LOGGER,
            logging.INFO,
            "worker.temporal.tzdb_audit_run_completed",
            job_type=JOB_TEMPORAL_TZDB_UPGRADE_AUDIT,
            plans_audited=total_audited,
            finding_count=total_findings,
            pages_processed=pages_processed,
            outcome="audited" if total_audited > 0 else "noop",
        )

    async def handle_retention_purge_operational(ctx: JobContext) -> None:
        raw_days = ctx.payload.get("queue_retention_days")
        queue_retention_days = (
            _parse_strict_positive_int(raw_days, "payload.queue_retention_days")
            if raw_days is not None
            else settings.worker_queue_retention_days
        )
        batch_limit = settings.worker_purge_batch_limit
        max_batches = settings.worker_purge_max_batches

        total_idemp = 0
        total_outbox = 0
        total_jobs = 0
        batches_run = 0
        now = clock.now().astimezone(UTC)

        for _ in range(max_batches):
            now = clock.now().astimezone(UTC)
            async with SqlAlchemyUnitOfWork(
                session_factory,
                actor_context=DbActorContext.system("worker_retention_purge"),
            ) as uow:
                res = await purge_expired_operational_records(
                    uow.session,
                    now=now,
                    queue_retention_days=queue_retention_days,
                    batch_limit=batch_limit,
                )
                await uow.commit()
            batches_run += 1
            total_idemp += res.purged_idempotency
            total_outbox += res.purged_outbox
            total_jobs += res.purged_jobs
            if (
                res.purged_idempotency < batch_limit
                and res.purged_outbox < batch_limit
                and res.purged_jobs < batch_limit
            ):
                break

        total_purged = total_idemp + total_outbox + total_jobs
        async with SqlAlchemyUnitOfWork(
            session_factory,
            actor_context=DbActorContext.system("worker_retention_purge"),
        ) as uow:
            await audit_writer.record(
                uow.session,
                AuditEventInput(
                    actor_id=derive_system_actor_key("worker_retention_purge"),
                    actor_type=ActorType.SYSTEM,
                    action="worker.retention.operational_purged",
                    target_type="operational_retention",
                    target_id="global",
                    request_id=ctx.request_id,
                    correlation_id=ctx.correlation_id,
                    operation_id=f"sys:retention.purge:{format_utc_iso_canonical(now)}",
                    metadata={
                        "affected_count": total_purged,
                        "outcome": "purged" if total_purged > 0 else "noop",
                        "schedule_key": JOB_RETENTION_PURGE_OPERATIONAL,
                    },
                ),
            )
            await uow.commit()

        log_event(
            _LOGGER,
            logging.INFO,
            "worker.retention.operational_purged",
            job_type=JOB_RETENTION_PURGE_OPERATIONAL,
            purged_idempotency=total_idemp,
            purged_outbox=total_outbox,
            purged_jobs=total_jobs,
            batches_run=batches_run,
            outcome="purged" if total_purged > 0 else "noop",
        )

    registry.register(JOB_TRIP_LIFECYCLE_TRANSITION, handle_trip_lifecycle_transition)
    registry.register(JOB_TRIP_LIFECYCLE_CATCHUP_SWEEP, handle_trip_lifecycle_catchup_sweep)
    registry.register(JOB_SYNC_CHANGES_COMPACT, handle_sync_changes_compact)
    registry.register(JOB_TEMPORAL_TZDB_UPGRADE_AUDIT, handle_temporal_tzdb_upgrade_audit)
    registry.register(JOB_RETENTION_PURGE_OPERATIONAL, handle_retention_purge_operational)


__all__ = [
    "JOB_RETENTION_PURGE_OPERATIONAL",
    "JOB_SYNC_CHANGES_COMPACT",
    "JOB_TEMPORAL_TZDB_UPGRADE_AUDIT",
    "JOB_TRIP_LIFECYCLE_CATCHUP_SWEEP",
    "JOB_TRIP_LIFECYCLE_TRANSITION",
    "PRODUCTION_WORKER_JOB_TYPES",
    "register_production_worker_handlers",
]
