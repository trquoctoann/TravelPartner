from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import pytest

from travel_partner.platform.outbox import (
    build_lifecycle_dedup_key,
    build_notification_dedup_key,
    compute_retry_delay_seconds,
    format_utc_iso_canonical,
    is_future_milestone,
    sanitize_error_summary,
    schedule_generation_matches,
)
from travel_partner.worker import install_worker_signal_handlers


def test_lifecycle_and_notification_dedup_keys_are_generation_scoped_and_canonical() -> None:
    trip_id = uuid4()
    account_id = uuid4()
    checklist_id = uuid4()
    bkk_tz = timezone(timedelta(hours=7))
    boundary_bkk = datetime(2026, 12, 15, 20, 0, 0, tzinfo=bkk_tz)
    boundary_utc = datetime(2026, 12, 15, 13, 0, 0, tzinfo=UTC)

    # Identical UTC instant in different tz offsets produces identical canonical keys.
    k1 = build_lifecycle_dedup_key(
        trip_id=trip_id,
        target_status="ACTIVE",
        boundary_utc=boundary_bkk,
        schedule_generation=1,
    )
    k1_utc = build_lifecycle_dedup_key(
        trip_id=trip_id,
        target_status="ACTIVE",
        boundary_utc=boundary_utc,
        schedule_generation=1,
    )
    assert k1 == k1_utc
    assert k1 == f"trip.lifecycle:{trip_id}:ACTIVE:2026-12-15T13:00:00Z:gen1"

    # Returning to the same timestamp A at generation 3 produces a distinct key (A -> B -> A).
    k3 = build_lifecycle_dedup_key(
        trip_id=trip_id,
        target_status="ACTIVE",
        boundary_utc=boundary_utc,
        schedule_generation=3,
    )
    assert k3 != k1
    assert k3.endswith(":gen3")

    n1 = build_notification_dedup_key(
        channel="local_push",
        recipient_account_id=account_id,
        source_entity_type="checklist_item",
        source_entity_id=checklist_id,
        milestone_kind="T_MINUS_1D",
        occurrence_utc=boundary_bkk,
        schedule_generation=1,
    )
    assert n1 == (
        f"notify:local_push:{account_id}:checklist_item:{checklist_id}:"
        "T_MINUS_1D:2026-12-15T13:00:00Z:gen1"
    )
    n3 = build_notification_dedup_key(
        channel="local_push",
        recipient_account_id=account_id,
        source_entity_type="checklist_item",
        source_entity_id=checklist_id,
        milestone_kind="T_MINUS_1D",
        occurrence_utc=boundary_utc,
        schedule_generation=3,
    )
    assert n3 != n1
    assert n3.endswith(":gen3")


def test_dedup_key_validation_and_past_milestone_guard() -> None:
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    assert is_future_milestone(now + timedelta(seconds=1), now=now) is True
    assert is_future_milestone(now, now=now) is False
    assert is_future_milestone(now - timedelta(seconds=1), now=now) is False

    assert schedule_generation_matches(authoritative_generation=3, job_generation=3) is True
    assert schedule_generation_matches(authoritative_generation=3, job_generation=1) is False

    with pytest.raises(ValueError, match="timezone-aware"):
        format_utc_iso_canonical(datetime(2026, 12, 10, 12, 0, 0))
    with pytest.raises(ValueError, match="timezone-aware"):
        is_future_milestone(datetime(2026, 12, 10, 13, 0, 0), now=now)
    with pytest.raises(ValueError, match="target_status"):
        build_lifecycle_dedup_key(
            trip_id=uuid4(),
            target_status="CANCELLED",
            boundary_utc=now,
            schedule_generation=1,
        )
    with pytest.raises(ValueError, match="positive integer"):
        build_lifecycle_dedup_key(
            trip_id=uuid4(),
            target_status="ACTIVE",
            boundary_utc=now,
            schedule_generation=0,
        )
    with pytest.raises(ValueError, match="must not contain ':'"):
        build_notification_dedup_key(
            channel="bad:channel",
            recipient_account_id=uuid4(),
            source_entity_type="trip",
            source_entity_id=uuid4(),
            milestone_kind="T_MINUS_1D",
            occurrence_utc=now,
            schedule_generation=1,
        )


def test_retry_backoff_bounds_and_secret_redaction_cover_jwt_and_dsn() -> None:
    for attempt in range(1, 7):
        base = min(300.0, 2.0 * (2.0 ** (attempt - 1)))
        for _ in range(15):
            delay = compute_retry_delay_seconds(
                attempt_count=attempt,
                base_seconds=2.0,
                max_seconds=300.0,
            )
            assert base <= delay <= min(300.0, base * 1.25)

    assert (
        sanitize_error_summary(
            "Upstream rejected Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3OCJ9.sig"
        )
        == "Job execution failed."
    )
    assert (
        sanitize_error_summary(
            "Driver failed postgresql+psycopg://tp_worker:secret_pw@127.0.0.1:5432/travel_partner_test"
        )
        == "Job execution failed."
    )


async def test_install_worker_signal_handlers_binds_cleanly_without_error() -> None:
    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()
    install_worker_signal_handlers(loop, stop_event)
    assert not stop_event.is_set()
