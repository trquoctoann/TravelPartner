"""Subprocess worker harness for EXP-JOB-06 (real OS SIGKILL crash, reclaim & lease heartbeat)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys
from collections.abc import Callable, Coroutine
from pathlib import Path
from types import FrameType
from typing import Any

from sqlalchemy import text

from tests.integration.spike_job_01.job01_prototype import SpikeJobRunner
from travel_partner.core.clock import SystemUtcClock
from travel_partner.core.ports import JobContext
from travel_partner.main import selector_loop_factory
from travel_partner.platform.database import create_async_db_engine, create_session_factory


def _write_json(path: str, data: dict[str, object]) -> None:
    Path(path).write_text(json.dumps(data), encoding="utf-8")


async def _run(args: argparse.Namespace) -> None:
    db_url = os.environ["TP_SPIKE_WORKER_DB_URL"]
    engine = create_async_db_engine(
        db_url, pool_size=2, max_overflow=0, connect_timeout_seconds=3.0
    )
    sf = create_session_factory(engine)
    clock = SystemUtcClock()
    done_event = asyncio.Event()
    stop_event = asyncio.Event()
    received_signals: list[int] = []
    loop = asyncio.get_running_loop()

    def _on_stop_signal(signum: int, _frame: FrameType | None) -> None:
        received_signals.append(signum)
        loop.call_soon_threadsafe(stop_event.set)

    if args.mode == "signal_drain":
        signal.signal(signal.SIGTERM, _on_stop_signal)
        signal.signal(signal.SIGINT, _on_stop_signal)
        if hasattr(signal, "SIGBREAK"):
            signal.signal(signal.SIGBREAK, _on_stop_signal)

    async def _crash_handler(ctx: JobContext) -> None:
        await asyncio.to_thread(
            _write_json,
            args.marker_file,
            {
                "pid": os.getpid(),
                "worker_id": args.worker_id,
                "job_id": str(ctx.job_id),
                "lease_token": str(ctx.lease_token),
                "attempt_count": ctx.attempt_count,
            },
        )
        await asyncio.sleep(60.0)

    async def _reclaim_handler(ctx: JobContext) -> None:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    f"INSERT INTO public.{args.effect_table} (dedup_key, worker_id, attempt_count) "  # noqa: S608
                    "VALUES (:k, :w, :a) ON CONFLICT (dedup_key) DO NOTHING"
                ),
                {"k": ctx.dedup_key, "w": args.worker_id, "a": ctx.attempt_count},
            )
        done_event.set()

    async def _heartbeat_handler(ctx: JobContext) -> None:
        await asyncio.sleep(args.hold_seconds)
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    f"INSERT INTO public.{args.effect_table} (dedup_key, worker_id, attempt_count) "  # noqa: S608
                    "VALUES (:k, :w, :a) ON CONFLICT (dedup_key) DO NOTHING"
                ),
                {"k": ctx.dedup_key, "w": args.worker_id, "a": ctx.attempt_count},
            )
        done_event.set()

    async def _signal_drain_handler(ctx: JobContext) -> None:
        if args.marker_file:
            await asyncio.to_thread(
                _write_json,
                args.marker_file,
                {
                    "status": "in_flight",
                    "pid": os.getpid(),
                    "worker_id": args.worker_id,
                    "job_id": str(ctx.job_id),
                    "dedup_key": ctx.dedup_key,
                },
            )
        await asyncio.sleep(args.hold_seconds)
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    f"INSERT INTO public.{args.effect_table} (dedup_key, worker_id, attempt_count) "  # noqa: S608
                    "VALUES (:k, :w, :a) ON CONFLICT (dedup_key) DO NOTHING"
                ),
                {"k": ctx.dedup_key, "w": args.worker_id, "a": ctx.attempt_count},
            )

    handlers: dict[str, Callable[[JobContext], Coroutine[Any, Any, None]]] = {
        str(args.job_type): (
            _crash_handler
            if args.mode == "crash"
            else _heartbeat_handler
            if args.mode == "heartbeat"
            else _signal_drain_handler
            if args.mode == "signal_drain"
            else _reclaim_handler
        )
    }

    runner = SpikeJobRunner(
        session_factory=sf,
        handlers=handlers,
        clock=clock,
        worker_id=args.worker_id,
        lease_seconds=args.lease_seconds,
        enable_heartbeat=(args.mode == "heartbeat"),
        heartbeat_interval_seconds=max(0.2, args.lease_seconds / 3.0),
    )

    try:
        if args.mode == "signal_drain":
            outcomes = await runner.run_batch(max_slots=10, stop_event=stop_event)
            if args.result_file:
                await asyncio.to_thread(
                    _write_json,
                    args.result_file,
                    {
                        "pid": os.getpid(),
                        "worker_id": args.worker_id,
                        "outcomes": outcomes,
                        "received_signals": received_signals,
                        "stop_event_set": stop_event.is_set(),
                    },
                )
        else:
            for _ in range(120):
                outcomes = await runner.run_batch(max_slots=1)
                if done_event.is_set() and "succeeded" in outcomes:
                    break
                await asyncio.sleep(0.05)
            if args.marker_file and args.mode == "heartbeat":
                await asyncio.to_thread(
                    _write_json,
                    args.marker_file,
                    {
                        "pid": os.getpid(),
                        "worker_id": args.worker_id,
                        "renewals_completed": runner.renewals_completed,
                    },
                )
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--mode", choices=["crash", "reclaim", "heartbeat", "signal_drain"], required=True
    )
    parser.add_argument("--worker-id", required=True)
    parser.add_argument("--job-type", required=True)
    parser.add_argument("--effect-table", default="")
    parser.add_argument("--lease-seconds", type=float, default=2.0)
    parser.add_argument("--hold-seconds", type=float, default=3.2)
    parser.add_argument("--marker-file", default="")
    parser.add_argument("--result-file", default="")
    args = parser.parse_args()

    loop_factory = selector_loop_factory if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=loop_factory) as runner:
        runner.run(_run(args))


if __name__ == "__main__":
    main()
