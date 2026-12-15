"""Fast unit tests for R1.2-B3 worker config, deferred outbox holds, schedule policy, and tzdb."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from typing import Any

import pytest

from travel_partner.bootstrap import worker as worker_bootstrap_mod
from travel_partner.bootstrap.config import SettingsValidationError, load_worker_settings
from travel_partner.bootstrap.worker import create_worker_runtime
from travel_partner.bootstrap.worker_handlers import (
    PRODUCTION_WORKER_JOB_TYPES,
    _reconstruct_events_for_tzdb_audit,
)
from travel_partner.core.auth import AuthorizationRequest, Principal
from travel_partner.modules.itinerary.domain.temporal import audit_tzdb_upgrade
from travel_partner.platform.metrics import WorkerMetrics
from travel_partner.platform.outbox import (
    CANONICAL_WORKER_SCHEDULES,
    DEFERRED_OUTBOX_EVENT_TYPES,
    JobHandlerRegistry,
)
from travel_partner.platform.worker_operator import (
    WorkerOperatorPolicyAuthorizer,
    build_trusted_operator_principal,
)


class _SimulatedTzProvider:
    """Deterministic simulated TzProvider shifting Asia/Bangkok from +07:00 to +08:00."""

    def __init__(self, *, tzdb_version: str, offset_hours: int) -> None:
        self.tzdb_version = tzdb_version
        self._tz = timezone(timedelta(hours=offset_hours))

    def get_tzinfo(self, iana_timezone: str) -> tzinfo:
        if iana_timezone == "Asia/Bangkok":
            return self._tz
        return UTC


def test_b3_worker_settings_enabled_schedules_and_pause_config() -> None:
    default_ws = load_worker_settings(env_file=None)
    assert default_ws.worker_enabled_schedules == CANONICAL_WORKER_SCHEDULES
    summary = default_ws.redacted_summary()
    assert summary["worker_enabled_schedules"] == list(CANONICAL_WORKER_SCHEDULES)

    paused_none = load_worker_settings(env_file=None, worker_enabled_schedules="none")
    assert paused_none.worker_enabled_schedules == ()

    paused_empty = load_worker_settings(env_file=None, worker_enabled_schedules="")
    assert paused_empty.worker_enabled_schedules == ()

    subset = load_worker_settings(
        env_file=None,
        worker_enabled_schedules="trip.lifecycle.catchup_sweep,sync.changes.compact",
    )
    assert subset.worker_enabled_schedules == (
        "trip.lifecycle.catchup_sweep",
        "sync.changes.compact",
    )

    with pytest.raises(SettingsValidationError):
        load_worker_settings(env_file=None, worker_enabled_schedules="unknown.schedule")


def test_b3_worker_runtime_composition_defaults_and_custom_registry_isolation() -> None:
    ws = load_worker_settings(env_file=None)
    prod_rt = create_worker_runtime(ws)
    assert prod_rt._register_default_handlers is True
    assert prod_rt._sync_schedules_on_startup is True

    custom_reg = JobHandlerRegistry()
    harness_rt = create_worker_runtime(ws, registry=custom_reg)
    assert harness_rt._register_default_handlers is False
    assert harness_rt._sync_schedules_on_startup is False

    assert len(PRODUCTION_WORKER_JOB_TYPES) == 5
    assert set(CANONICAL_WORKER_SCHEDULES).issubset(PRODUCTION_WORKER_JOB_TYPES)


def test_b3_deferred_outbox_metrics_separate_held_intents_from_executable_queue() -> None:
    assert {
        "reminder.booking.changed",
        "reminder.booking.cancelled",
        "reminder.checklist.scheduled",
        "reminder.checklist.cancelled",
        "reminder.trip.lifecycle.cancelled",
        "temporal.tzdb_upgrade.review_required",
    } == DEFERRED_OUTBOX_EVENT_TYPES

    now = datetime(2026, 8, 10, 12, 0, 0, tzinfo=UTC)
    metrics = WorkerMetrics()
    metrics.update_outbox_snapshot(
        rows=[],
        now=now,
        deferred_rows=[
            ("reminder.booking.changed", 3),
            ("temporal.tzdb_upgrade.review_required", 1),
        ],
    )
    assert (
        metrics.outbox_pending_messages.labels(event_type="reminder.booking.changed")._value.get()
        == 0
    )
    assert (
        metrics.outbox_deferred_held_messages.labels(
            event_type="reminder.booking.changed"
        )._value.get()
        == 3
    )
    assert (
        metrics.outbox_deferred_held_messages.labels(
            event_type="temporal.tzdb_upgrade.review_required"
        )._value.get()
        == 1
    )

    # Clean poll after cancellation drops deferred held gauge back to 0 cleanly
    metrics.update_outbox_snapshot(rows=[], now=now, deferred_rows=[])
    assert (
        metrics.outbox_deferred_held_messages.labels(
            event_type="reminder.booking.changed"
        )._value.get()
        == 0
    )


@pytest.mark.asyncio
async def test_b3_worker_operator_schedule_policy_fail_closed() -> None:
    authz = WorkerOperatorPolicyAuthorizer(allowed_operators=["ops-alice"])
    op_principal = build_trusted_operator_principal("ops-alice")
    dec_list = await authz.authorize(
        AuthorizationRequest(
            principal=op_principal,
            action="worker.schedule.list",
            resource_type="schedule",
            resource_id="*",
        )
    )
    assert dec_list.allowed is True

    dec_manage = await authz.authorize(
        AuthorizationRequest(
            principal=op_principal,
            action="worker.schedule.manage",
            resource_type="schedule",
            resource_id="sync.changes.compact",
        )
    )
    assert dec_manage.allowed is True

    # Ordinary customer principal DENIED even if claiming worker.schedule.manage scope!
    app_principal = Principal(
        issuer="https://auth.example.com",
        subject="customer-1",
        scopes=frozenset({"worker.schedule.manage", "trips:write"}),
        internal_account_id="00000000-0000-0000-0000-000000000001",
        token_role="authenticated",
    )
    dec_app = await authz.authorize(
        AuthorizationRequest(
            principal=app_principal,
            action="worker.schedule.manage",
            resource_type="schedule",
            resource_id="sync.changes.compact",
        )
    )
    assert dec_app.allowed is False


def test_b3_reconstruct_tzdb_events_strips_titles_and_audits_nondestructively() -> None:
    raw = (
        {
            "item_id": "dinner-1",
            "title": "Private Family Dinner PII",
            "time_basis": "FIXED_LOCAL",
            "local_date": "2026-08-12",
            "local_time": "19:00:00",
            "iana_timezone": "Asia/Bangkok",
            "utc_instant": "2026-08-12T12:00:00Z",
            "offset_at_confirmation_seconds": 25200,
            "fold": 0,
            "disambiguation": "EARLIER",
            "duration_minutes": 90,
            "is_hard_booking": False,
            "tzdb_version": "2026a",
        },
        {
            "item_id": "flight-1",
            "title": "Secret Flight PNR ABC123",
            "time_basis": "FIXED_INSTANT",
            "local_date": "2026-08-12",
            "local_time": "10:00:00",
            "iana_timezone": "Asia/Bangkok",
            "utc_instant": "2026-08-12T03:00:00Z",
            "offset_at_confirmation_seconds": 25200,
            "is_hard_booking": True,
            "tzdb_version": "2026a",
        },
        {
            "item_id": "date-only-1",
            "title": "Passport expiry",
            "time_basis": "DATE_ONLY",
            "local_date": "2026-08-12",
            "local_time": None,
            "iana_timezone": "Asia/Bangkok",
            "utc_instant": None,
            "tzdb_version": "2026a",
        },
    )
    events = _reconstruct_events_for_tzdb_audit(raw)
    assert len(events) == 2
    assert all(ev.title == "" for ev in events)

    # Simulated tzdb upgrade (+07:00 -> +08:00) detects BOTH basis findings without mutating source
    sim_provider = _SimulatedTzProvider(tzdb_version="2026b-sim", offset_hours=8)
    findings = audit_tzdb_upgrade(events, new_tz_provider=sim_provider)
    by_id = {f.event_id: f for f in findings}
    assert by_id["dinner-1"].kind == "FIXED_LOCAL_UTC_SHIFT"
    assert by_id["dinner-1"].reminder_reschedule_required is True
    assert by_id["flight-1"].kind == "FIXED_INSTANT_LOCAL_DISPLAY_SHIFT"
    assert by_id["flight-1"].new_utc_instant == by_id["flight-1"].old_utc_instant
    assert by_id["flight-1"].user_review_required is True


@pytest.mark.asyncio
async def test_b3_worker_lifespan_disposes_engine_when_cancelled_during_schedule_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cancelling during B3 startup schedule sync must dispose DB engine cleanly."""
    disposed = 0
    sync_started = asyncio.Event()
    never = asyncio.Event()

    class _FakeEngine:
        async def dispose(self) -> None:
            nonlocal disposed
            disposed += 1

    async def _noop_validate(_engine: Any, *, expected_role: str) -> None:
        _ = expected_role

    async def _blocking_sync(_sf: Any, *, enabled_schedules: Any, clock: Any) -> dict[str, bool]:
        _ = (enabled_schedules, clock)
        sync_started.set()
        await never.wait()
        return {}

    monkeypatch.setattr(
        worker_bootstrap_mod, "create_async_db_engine", lambda *a, **k: _FakeEngine()
    )
    monkeypatch.setattr(worker_bootstrap_mod, "validate_worker_database_role", _noop_validate)
    monkeypatch.setattr(worker_bootstrap_mod, "create_session_factory", lambda _e: object())
    monkeypatch.setattr(worker_bootstrap_mod, "sync_worker_schedules", _blocking_sync)

    ws = load_worker_settings(
        env_file=None,
        database_enabled=True,
        database_url="postgresql+psycopg://tp_worker:pw@127.0.0.1:5432/travel_partner_test",
        metrics_enabled=False,
    )
    runtime = create_worker_runtime(ws)

    async def _enter() -> None:
        async with runtime.lifespan():
            raise AssertionError("lifespan must not yield after startup cancellation")

    task = asyncio.create_task(_enter())
    await asyncio.wait_for(sync_started.wait(), timeout=2.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert disposed == 1
    assert runtime.resources is None
