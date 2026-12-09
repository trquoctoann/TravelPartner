from __future__ import annotations

import importlib

import pytest

from travel_partner.bootstrap.config import load_worker_settings
from travel_partner.bootstrap.worker import create_worker_runtime
from travel_partner.core.ports import JobContext
from travel_partner.platform.outbox import (
    JobHandlerRegistry,
    compute_retry_delay_seconds,
    sanitize_error_code,
    sanitize_error_summary,
)


def test_compute_retry_delay_exponential_cap_and_bounded_jitter() -> None:
    assert (
        compute_retry_delay_seconds(
            attempt_count=1, base_seconds=2.0, max_seconds=300.0, jitter_fraction=0.0
        )
        == 2.0
    )
    assert (
        compute_retry_delay_seconds(
            attempt_count=2, base_seconds=2.0, max_seconds=300.0, jitter_fraction=0.0
        )
        == 4.0
    )
    assert (
        compute_retry_delay_seconds(
            attempt_count=3, base_seconds=2.0, max_seconds=300.0, jitter_fraction=0.25
        )
        == 10.0
    )
    # Huge attempt counts never overflow and remain capped at max_seconds.
    assert (
        compute_retry_delay_seconds(
            attempt_count=99, base_seconds=2.0, max_seconds=60.0, jitter_fraction=0.25
        )
        == 60.0
    )

    for _ in range(20):
        delay = compute_retry_delay_seconds(attempt_count=2, base_seconds=2.0, max_seconds=300.0)
        assert 4.0 <= delay <= 5.0


def test_error_summary_and_code_sanitization_redacts_secrets() -> None:
    assert sanitize_error_code("provider_timeout") == "PROVIDER_TIMEOUT"
    assert sanitize_error_code("bad code with spaces!") == "HANDLER_ERROR"

    assert (
        sanitize_error_summary("failed with Bearer eyJabc123456.eyJdef123456.sig")
        == "Job execution failed."
    )
    assert (
        sanitize_error_summary("connect postgresql+psycopg://user:pw@host/db failed")
        == "Job execution failed."
    )
    assert (
        sanitize_error_summary("https://bucket.example/obj?X-Amz-Signature=deadbeef")
        == "Job execution failed."
    )
    assert sanitize_error_summary("line1\n  line2\t") == "line1 line2"
    long_summary = sanitize_error_summary("a" * 400)
    assert len(long_summary) == 256
    assert long_summary.endswith("...")


def test_job_handler_registry_starts_empty_and_rejects_duplicate_registration() -> None:
    registry = JobHandlerRegistry()
    assert registry.registered_types() == frozenset()

    async def _noop_test_only(ctx: JobContext) -> None:
        _ = ctx

    registry.register("test.job", _noop_test_only)
    assert registry.get("test.job") is _noop_test_only
    assert registry.registered_types() == frozenset({"test.job"})

    with pytest.raises(ValueError, match="already registered"):
        registry.register("test.job", _noop_test_only)

    registry.register("test.job", _noop_test_only, replace=True)


async def test_worker_module_import_is_pure_and_lifespan_requires_database() -> None:
    worker_mod = importlib.import_module("travel_partner.worker")
    assert callable(worker_mod.main)

    settings = load_worker_settings(
        env_file=None,
        database_enabled=False,
        database_url="postgresql+psycopg://tp_worker:super_secret@127.0.0.1:5432/travel_partner_test",
    )
    summary = settings.redacted_summary()
    assert "super_secret" not in str(summary)
    assert summary["database_url_configured"] is True

    runtime = create_worker_runtime(settings)
    assert runtime.resources is None

    with pytest.raises(RuntimeError, match="TP_DATABASE_ENABLED"):
        async with runtime.lifespan():
            pass
