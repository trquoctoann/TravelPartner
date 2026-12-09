from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
from prometheus_client.parser import text_string_to_metric_families
from sqlalchemy import delete

from travel_partner.bootstrap.config import load_worker_settings
from travel_partner.bootstrap.worker import create_worker_runtime
from travel_partner.core.clock import FixedClock
from travel_partner.core.ports import (
    JobContext,
    OutboxMessageInput,
    PermanentJobError,
    RetryableJobError,
)
from travel_partner.platform.database import create_async_db_engine, create_session_factory
from travel_partner.platform.metrics import WorkerMetrics
from travel_partner.platform.models import JobRecordModel, OutboxMessageModel
from travel_partner.platform.outbox import (
    JobHandlerRegistry,
    OutboxWriter,
    collect_job_queue_snapshot,
    collect_outbox_queue_snapshot,
)
from travel_partner.platform.uow import SqlAlchemyUnitOfWork

pytestmark = pytest.mark.integration


def _parse_metrics(text: str) -> dict[str, list[Any]]:
    parsed: dict[str, list[Any]] = {}
    for family in text_string_to_metric_families(text):
        parsed[family.name] = list(family.samples)
    return parsed


def _sample_value(
    metrics: dict[str, list[Any]],
    family_name: str,
    sample_name: str,
    labels: dict[str, str],
) -> float:
    for sample in metrics.get(family_name, ()):
        if sample.name == sample_name and sample.labels == labels:
            return float(sample.value)
    raise AssertionError(f"Metric sample {sample_name}{labels} not found in {family_name}")


async def test_worker_metrics_queue_snapshots_staleness_and_private_http_scrape(
    app_db_url: str,
    worker_db_url: str,
) -> None:
    """Verify real PostgreSQL queue gauges, future-job exclusion, staleness, and HTTP /metrics."""
    base_time = datetime(2026, 11, 17, 10, 0, 0, tzinfo=UTC)
    clock = FixedClock(base_time)
    prefix = f"obs-{uuid4().hex[:8]}"
    ev_ok = f"test.{prefix}.ok"
    ev_retry = f"test.{prefix}.retry"
    ev_dlq = f"test.{prefix}.dlq"
    ev_future = f"test.{prefix}.future"

    engine = create_async_db_engine(
        app_db_url,
        pool_size=4,
        max_overflow=0,
        connect_timeout_seconds=3.0,
    )
    session_factory = create_session_factory(engine)
    writer = OutboxWriter(clock)
    metrics = WorkerMetrics(
        allowed_event_types=(ev_ok, ev_retry, ev_dlq, ev_future),
        allowed_job_types=(ev_ok, ev_retry, ev_dlq, ev_future),
    )

    try:
        # 1. Seed 2 due outbox messages (one 45s old, one 10s old) + 1 future job + 1 due job.
        async with SqlAlchemyUnitOfWork(session_factory) as uow:
            await writer.enqueue(
                uow.session,
                OutboxMessageInput(
                    event_type=ev_ok,
                    dedup_key=f"{prefix}-ok-1",
                    aggregate_type="test",
                    aggregate_id="1",
                    payload={"step": "ok"},
                    available_at=base_time - timedelta(seconds=45),
                ),
            )
            await writer.enqueue(
                uow.session,
                OutboxMessageInput(
                    event_type=ev_retry,
                    dedup_key=f"{prefix}-retry-1",
                    aggregate_type="test",
                    aggregate_id="2",
                    payload={"step": "retry"},
                    available_at=base_time - timedelta(seconds=10),
                ),
            )
            await writer.enqueue(
                uow.session,
                OutboxMessageInput(
                    event_type=ev_dlq,
                    dedup_key=f"{prefix}-dlq-1",
                    aggregate_type="test",
                    aggregate_id="3",
                    payload={"step": "dlq"},
                    available_at=base_time - timedelta(seconds=5),
                ),
            )
            # Directly seed one due job (30s old) and one future-scheduled job (+600s).
            uow.session.add(
                JobRecordModel(
                    id=uuid4(),
                    job_type=ev_ok,
                    dedup_key=f"{prefix}-direct-due",
                    source_outbox_id=None,
                    payload_json={"direct": True},
                    status="PENDING",
                    attempt_count=0,
                    max_attempts=3,
                    available_at=base_time - timedelta(seconds=30),
                    created_at=base_time - timedelta(seconds=30),
                    updated_at=base_time - timedelta(seconds=30),
                )
            )
            uow.session.add(
                JobRecordModel(
                    id=uuid4(),
                    job_type=ev_future,
                    dedup_key=f"{prefix}-direct-future",
                    source_outbox_id=None,
                    payload_json={"future": True},
                    status="PENDING",
                    attempt_count=0,
                    max_attempts=3,
                    available_at=base_time + timedelta(seconds=600),
                    created_at=base_time,
                    updated_at=base_time,
                )
            )
            await uow.commit()

        # 2. Collect snapshots before dispatch/run and verify exact counts & ages.
        await collect_outbox_queue_snapshot(session_factory, clock=clock, metrics=metrics)
        await collect_job_queue_snapshot(session_factory, clock=clock, metrics=metrics)
        before_parsed = _parse_metrics(metrics.render_prometheus()[0].decode("utf-8"))

        assert (
            _sample_value(
                before_parsed,
                "outbox_pending_messages",
                "outbox_pending_messages",
                {"event_type": ev_ok},
            )
            == 1.0
        )
        assert (
            _sample_value(
                before_parsed,
                "outbox_oldest_undispatched_age_seconds",
                "outbox_oldest_undispatched_age_seconds",
                {"event_type": ev_ok},
            )
            == 45.0
        )
        assert (
            _sample_value(
                before_parsed,
                "job_pending",
                "job_pending",
                {"job_type": ev_ok},
            )
            == 1.0
        )
        assert (
            _sample_value(
                before_parsed,
                "job_oldest_due_age_seconds",
                "job_oldest_due_age_seconds",
                {"job_type": ev_ok},
            )
            == 30.0
        )
        # Future-scheduled jobs MUST NOT be counted as due job_pending!
        assert (
            _sample_value(
                before_parsed,
                "job_pending",
                "job_pending",
                {"job_type": ev_future},
            )
            == 0.0
        )
        assert (
            _sample_value(
                before_parsed,
                "queue_last_successful_poll_timestamp_seconds",
                "queue_last_successful_poll_timestamp_seconds",
                {"stage": "dispatcher"},
            )
            == base_time.timestamp()
        )
        assert (
            _sample_value(
                before_parsed,
                "queue_last_successful_poll_timestamp_seconds",
                "queue_last_successful_poll_timestamp_seconds",
                {"stage": "runner"},
            )
            == base_time.timestamp()
        )

        # 3. Poll error MUST leave gauges untouched (not zeroed) and keep poll timestamp stale.
        clock.advance(timedelta(seconds=120))

        def _failing_session_factory() -> Any:
            raise RuntimeError("simulated database outage")

        with pytest.raises(RuntimeError, match="simulated database outage"):
            await collect_outbox_queue_snapshot(
                _failing_session_factory,  # type: ignore[arg-type]
                clock=clock,
                metrics=metrics,
            )
        stale_parsed = _parse_metrics(metrics.render_prometheus()[0].decode("utf-8"))
        assert (
            _sample_value(
                stale_parsed,
                "outbox_pending_messages",
                "outbox_pending_messages",
                {"event_type": ev_ok},
            )
            == 1.0
        )
        assert (
            _sample_value(
                stale_parsed,
                "queue_last_successful_poll_timestamp_seconds",
                "queue_last_successful_poll_timestamp_seconds",
                {"stage": "dispatcher"},
            )
            == base_time.timestamp()
        )

        # 4. Run full WorkerRuntime with private loopback HTTP /metrics server on ephemeral port.
        registry = JobHandlerRegistry()

        async def _ok_handler(_ctx: JobContext) -> None:
            return None

        async def _retry_handler(_ctx: JobContext) -> None:
            raise RetryableJobError(
                error_code="TEMP_DOWN",
                safe_summary="Transient provider error",
            )

        async def _dlq_handler(_ctx: JobContext) -> None:
            raise PermanentJobError(
                error_code="INVALID_PAYLOAD",
                safe_summary="Permanent schema error",
            )

        registry.register(ev_ok, _ok_handler)
        registry.register(ev_retry, _retry_handler)
        registry.register(ev_dlq, _dlq_handler)

        worker_settings = load_worker_settings(
            env_file=None,
            database_enabled=True,
            database_url=worker_db_url,
            metrics_enabled=True,
            worker_metrics_host="127.0.0.1",
            worker_batch_size=10,
            worker_max_attempts=3,
        )
        runtime = create_worker_runtime(
            worker_settings,
            clock=clock,
            registry=registry,
            metrics=metrics,
            metrics_server_port_override=0,
        )

        async with runtime.lifespan() as resources:
            assert resources.metrics_server is not None
            port = resources.metrics_server.bound_port
            assert port is not None and port > 0

            dispatched, outcomes = await runtime.run_cycle()
            assert dispatched == 3
            assert sorted(outcomes) == ["dead_letter", "retry", "succeeded", "succeeded"]

            # Scrape live private HTTP /metrics endpoint on loopback.
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as http_client:
                resp_metrics = await http_client.get("/metrics")
                assert resp_metrics.status_code == 200
                assert resp_metrics.headers["cache-control"] == "no-store"

                resp_other = await http_client.get("/health")
                assert resp_other.status_code == 404

                resp_post = await http_client.post("/metrics")
                assert resp_post.status_code == 405
                assert resp_post.headers.get("allow") == "GET, HEAD"

            scraped = _parse_metrics(resp_metrics.text)
            assert (
                _sample_value(
                    scraped,
                    "worker_jobs",
                    "worker_jobs_total",
                    {"job_type": ev_ok, "outcome": "success"},
                )
                == 2.0
            )
            assert (
                _sample_value(
                    scraped,
                    "worker_jobs",
                    "worker_jobs_total",
                    {"job_type": ev_retry, "outcome": "retry"},
                )
                == 1.0
            )
            assert (
                _sample_value(
                    scraped,
                    "worker_jobs",
                    "worker_jobs_total",
                    {"job_type": ev_dlq, "outcome": "dead_letter"},
                )
                == 1.0
            )
            assert (
                _sample_value(
                    scraped,
                    "worker_job_duration_seconds",
                    "worker_job_duration_seconds_count",
                    {"job_type": ev_ok, "outcome": "success"},
                )
                == 2.0
            )
            # Clean poll reset outbox_pending_messages & due job_pending to 0 (future excluded).
            assert (
                _sample_value(
                    scraped,
                    "outbox_pending_messages",
                    "outbox_pending_messages",
                    {"event_type": ev_ok},
                )
                == 0.0
            )
            assert (
                _sample_value(
                    scraped,
                    "job_pending",
                    "job_pending",
                    {"job_type": ev_ok},
                )
                == 0.0
            )
            assert (
                _sample_value(
                    scraped,
                    "job_pending",
                    "job_pending",
                    {"job_type": ev_future},
                )
                == 0.0
            )

            # 5. OBS-06 stage isolation: advance clock within retry backoff (< 2s) & run ONLY
            # runner on an empty due queue while dispatcher is stopped -> runner advances,
            # dispatcher stays stale.
            dispatcher_ts_before = clock.now().timestamp()
            clock.advance(timedelta(seconds=1))
            empty_outcomes = await resources.runner.run_batch()
            assert empty_outcomes == []

            stage_parsed = _parse_metrics(metrics.render_prometheus()[0].decode("utf-8"))
            assert (
                _sample_value(
                    stage_parsed,
                    "queue_last_successful_poll_timestamp_seconds",
                    "queue_last_successful_poll_timestamp_seconds",
                    {"stage": "runner"},
                )
                == clock.now().timestamp()
            )
            assert (
                _sample_value(
                    stage_parsed,
                    "queue_last_successful_poll_timestamp_seconds",
                    "queue_last_successful_poll_timestamp_seconds",
                    {"stage": "dispatcher"},
                )
                == dispatcher_ts_before
            )
    finally:
        async with SqlAlchemyUnitOfWork(session_factory) as cleanup_uow:
            await cleanup_uow.session.execute(
                delete(JobRecordModel).where(JobRecordModel.dedup_key.like(f"{prefix}%"))
            )
            await cleanup_uow.session.execute(
                delete(OutboxMessageModel).where(OutboxMessageModel.dedup_key.like(f"{prefix}%"))
            )
            await cleanup_uow.commit()
        await engine.dispose()
