"""Production-runtime subprocess worker harness for R1.2-B0 process & OS signal proofs."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import text

from tests.integration.conftest import assert_safe_worker_test_database_url
from travel_partner.bootstrap.config import load_worker_settings
from travel_partner.bootstrap.worker import create_worker_runtime
from travel_partner.core.ports import JobContext
from travel_partner.main import selector_loop_factory
from travel_partner.platform.database import create_async_db_engine
from travel_partner.platform.outbox import JobHandlerRegistry
from travel_partner.worker import install_worker_signal_handlers

_SAFE_TABLE_RE = re.compile(r"^_b0_eff_[a-z0-9_]{4,32}$")


def _write_json(path: str, payload: dict[str, Any]) -> None:
    Path(path).write_text(json.dumps(payload), encoding="utf-8")


async def _run(args: argparse.Namespace) -> None:
    if not _SAFE_TABLE_RE.fullmatch(args.effect_table):
        raise ValueError(f"Unsafe scratch table identifier: {args.effect_table!r}")
    worker_url = os.environ["TP_TEST_WORKER_URL"]
    assert_safe_worker_test_database_url(
        worker_url,
        allow_remote=os.environ.get("TP_ALLOW_REMOTE_TEST_DB") == "1",
    )
    settings = load_worker_settings(
        env_file=None,
        database_enabled=True,
        database_url=worker_url,
        db_pool_size=3,
        db_max_overflow=0,
        worker_poll_seconds=0.05,
        worker_batch_size=args.batch_size,
        worker_lease_seconds=args.lease_seconds,
        worker_max_attempts=3,
        metrics_enabled=args.enable_metrics,
        worker_metrics_host="127.0.0.1",
    )

    effect_engine = create_async_db_engine(
        worker_url, pool_size=1, max_overflow=0, connect_timeout_seconds=3.0
    )
    registry = JobHandlerRegistry()
    stop_event = asyncio.Event()
    completed_slots = 0
    observed_renewals = 0

    runtime = create_worker_runtime(
        settings,
        registry=registry,
        metrics_server_port_override=0 if args.enable_metrics else None,
        worker_id=args.worker_id,
        handler_timeout_seconds=max(30.0, args.hold_seconds * 4.0),
        enable_heartbeat=(args.mode != "crash"),
        heartbeat_interval_seconds=max(0.2, args.lease_seconds / 3.0),
    )

    async def _record_effect(ctx: JobContext) -> None:
        # Effects table is explicitly granted to tp_worker only inside this test's scratch setup.
        async with effect_engine.begin() as conn:
            await conn.execute(
                text(
                    f"INSERT INTO public.{args.effect_table} "  # noqa: S608
                    "(dedup_key, worker_id, attempt_count) VALUES (:dk, :wid, :att) "
                    "ON CONFLICT (dedup_key) DO NOTHING"
                ),
                {"dk": ctx.dedup_key, "wid": args.worker_id, "att": ctx.attempt_count},
            )

    if args.mode == "heartbeat":

        async def _heartbeat_handler(ctx: JobContext) -> None:
            nonlocal observed_renewals
            if args.ready_file:
                await asyncio.to_thread(
                    _write_json,
                    args.ready_file,
                    {
                        "pid": os.getpid(),
                        "worker_id": args.worker_id,
                        "job_id": str(ctx.job_id),
                        "lease_token": str(ctx.lease_token),
                    },
                )
            await asyncio.sleep(args.hold_seconds)
            await _record_effect(ctx)
            if runtime.resources is not None:
                observed_renewals = runtime.resources.runner.lease_renewals_succeeded
            stop_event.set()

        registry.register(args.job_type, _heartbeat_handler)

    elif args.mode == "crash":

        async def _crash_handler(ctx: JobContext) -> None:
            if args.ready_file:
                await asyncio.to_thread(
                    _write_json,
                    args.ready_file,
                    {
                        "pid": os.getpid(),
                        "worker_id": args.worker_id,
                        "job_id": str(ctx.job_id),
                        "lease_token": str(ctx.lease_token),
                        "attempt_count": ctx.attempt_count,
                    },
                )
            await asyncio.sleep(args.hold_seconds)

        registry.register(args.job_type, _crash_handler)

    elif args.mode == "reclaim":

        async def _reclaim_handler(ctx: JobContext) -> None:
            await _record_effect(ctx)
            stop_event.set()

        registry.register(args.job_type, _reclaim_handler)

    elif args.mode == "signal_drain":

        async def _signal_drain_handler(ctx: JobContext) -> None:
            nonlocal completed_slots
            if args.ready_file and completed_slots == 0:
                await asyncio.to_thread(
                    _write_json,
                    args.ready_file,
                    {
                        "pid": os.getpid(),
                        "worker_id": args.worker_id,
                        "job_id": str(ctx.job_id),
                        "dedup_key": ctx.dedup_key,
                    },
                )
            await asyncio.sleep(args.hold_seconds)
            await _record_effect(ctx)
            completed_slots += 1

        registry.register(args.job_type, _signal_drain_handler)

    install_worker_signal_handlers(asyncio.get_running_loop(), stop_event)

    closed_flag = False
    try:
        await runtime.run_forever(stop_event=stop_event)
        closed_flag = runtime.resources is None
    finally:
        await effect_engine.dispose()

    if args.result_file:
        await asyncio.to_thread(
            _write_json,
            args.result_file,
            {
                "pid": os.getpid(),
                "worker_id": args.worker_id,
                "mode": args.mode,
                "platform": sys.platform,
                "renewals": observed_renewals,
                "completed_slots": completed_slots,
                "runtime_closed": closed_flag,
            },
        )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode",
        choices=["heartbeat", "crash", "reclaim", "signal_drain"],
        required=True,
    )
    parser.add_argument("--worker-id", required=True)
    parser.add_argument("--job-type", required=True)
    parser.add_argument("--effect-table", required=True)
    parser.add_argument("--lease-seconds", type=int, default=1)
    parser.add_argument("--hold-seconds", type=float, default=1.0)
    parser.add_argument("--batch-size", type=int, default=5)
    parser.add_argument("--ready-file", default="")
    parser.add_argument("--result-file", default="")
    parser.add_argument("--enable-metrics", action="store_true")
    args = parser.parse_args()

    loop_factory = selector_loop_factory if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=loop_factory) as runner:
        runner.run(_run(args))


if __name__ == "__main__":
    main()
