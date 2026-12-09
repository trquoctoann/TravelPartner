"""Test-only subprocess worker harness used by real two-worker crash/lease integration tests."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from sqlalchemy import Column, Integer, MetaData, String, Table
from sqlalchemy.dialects.postgresql import insert as pg_insert

from tests.integration.conftest import assert_safe_worker_test_database_url
from travel_partner.bootstrap.config import load_worker_settings
from travel_partner.bootstrap.worker import create_worker_runtime
from travel_partner.core.ports import JobContext
from travel_partner.main import selector_loop_factory
from travel_partner.platform.database import create_async_db_engine
from travel_partner.platform.outbox import JobHandlerRegistry


def _write_ready_marker(path: str, payload: str) -> None:
    Path(path).write_text(payload, encoding="utf-8")


async def _run(args: argparse.Namespace) -> None:
    db_url = os.environ["TP_TEST_WORKER_URL"]
    assert_safe_worker_test_database_url(
        db_url,
        allow_remote=os.environ.get("TP_ALLOW_REMOTE_TEST_DB") == "1",
    )
    settings = load_worker_settings(
        env_file=None,
        database_enabled=True,
        database_url=db_url,
        db_pool_size=2,
        db_max_overflow=0,
        worker_poll_seconds=0.1,
        worker_batch_size=5,
        worker_lease_seconds=args.lease_seconds,
        worker_max_attempts=3,
    )
    registry = JobHandlerRegistry()
    completed = asyncio.Event()

    if args.mode == "crash":

        async def _stall_until_killed(ctx: JobContext) -> None:
            marker_payload = json.dumps(
                {
                    "pid": os.getpid(),
                    "worker_id": args.worker_id,
                    "job_id": str(ctx.job_id),
                    "lease_token": str(ctx.lease_token),
                    "attempt_count": ctx.attempt_count,
                }
            )
            await asyncio.to_thread(_write_ready_marker, args.ready_file, marker_payload)
            await asyncio.sleep(60.0)

        registry.register(args.job_type, _stall_until_killed)
    else:
        effect_engine = create_async_db_engine(
            db_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
        )
        effect_table = Table(
            args.table,
            MetaData(),
            Column("dedup_key", String(255), primary_key=True),
            Column("worker_id", String(128), nullable=False),
            Column("attempt_count", Integer, nullable=False),
            schema="public",
        )

        async def _complete_effect(ctx: JobContext) -> None:
            async with effect_engine.begin() as conn:
                await conn.execute(
                    pg_insert(effect_table)
                    .values(
                        dedup_key=ctx.dedup_key,
                        worker_id=args.worker_id,
                        attempt_count=ctx.attempt_count,
                    )
                    .on_conflict_do_nothing(index_elements=[effect_table.c.dedup_key])
                )
            completed.set()

        registry.register(args.job_type, _complete_effect)

    runtime = create_worker_runtime(
        settings,
        registry=registry,
        worker_id=args.worker_id,
        handler_timeout_seconds=120.0 if args.mode == "crash" else 10.0,
    )
    try:
        async with runtime.lifespan():
            for _ in range(80):
                _, outcomes = await runtime.run_cycle()
                if completed.is_set() and "succeeded" in outcomes:
                    break
                await asyncio.sleep(0.05)
    finally:
        if args.mode != "crash":
            await effect_engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["crash", "succeed"], required=True)
    parser.add_argument("--worker-id", required=True)
    parser.add_argument("--job-type", required=True)
    parser.add_argument("--table", required=True)
    parser.add_argument("--lease-seconds", type=int, default=1)
    parser.add_argument("--ready-file", default="")
    args = parser.parse_args()

    loop_factory = selector_loop_factory if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=loop_factory) as runner:
        runner.run(_run(args))


if __name__ == "__main__":
    main()
