from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import signal
import sys
from collections.abc import Sequence
from typing import TextIO
from uuid import UUID

from travel_partner.bootstrap.config import (
    SettingsValidationError,
    WorkerSettings,
    load_worker_settings,
)
from travel_partner.bootstrap.worker import create_worker_runtime
from travel_partner.core.clock import Clock, SystemUtcClock
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.main import selector_loop_factory
from travel_partner.platform.audit import AuditWriter
from travel_partner.platform.database import create_async_db_engine, create_session_factory
from travel_partner.platform.worker_db import validate_worker_database_role
from travel_partner.platform.worker_operator import (
    WorkerOperatorPolicyAuthorizer,
    discard_dead_letter_job,
    list_dead_letter_jobs,
    list_job_schedules,
    replay_dead_letter_job,
    resolve_cli_operator_principal,
    set_job_schedule_enabled,
)


def install_worker_signal_handlers(
    loop: asyncio.AbstractEventLoop,
    stop_event: asyncio.Event,
) -> None:
    """Bind POSIX SIGTERM/SIGINT (or Windows SIGBREAK/SIGINT fallback) to stop_event."""
    signals_to_bind: list[signal.Signals] = [signal.SIGINT, signal.SIGTERM]
    sigbreak = getattr(signal, "SIGBREAK", None)
    if isinstance(sigbreak, signal.Signals):
        signals_to_bind.append(sigbreak)

    def _threadsafe_stop(_signum: int, _frame: object) -> None:
        loop.call_soon_threadsafe(stop_event.set)

    for sig in signals_to_bind:
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError, RuntimeError, ValueError:
            with contextlib.suppress(OSError, RuntimeError, ValueError):
                signal.signal(sig, _threadsafe_stop)


async def _serve_worker(settings: WorkerSettings | None = None) -> None:
    resolved = settings if settings is not None else load_worker_settings()
    runtime = create_worker_runtime(resolved)
    stop_event = asyncio.Event()
    install_worker_signal_handlers(asyncio.get_running_loop(), stop_event)
    await runtime.run_forever(stop_event=stop_event)


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="travel-partner-worker",
        description="TravelPartner background worker daemon and audited DLQ operator CLI.",
    )
    subparsers = parser.add_subparsers(dest="command")
    subparsers.add_parser("run", help="Run the background worker daemon (default).")

    dlq_parser = subparsers.add_parser(
        "dlq",
        help="Authorized, audited dead-letter queue operations (requires operator allowlist).",
    )
    dlq_sub = dlq_parser.add_subparsers(dest="dlq_command", required=True)

    list_cmd = dlq_sub.add_parser("list", help="List sanitized dead-letter job metadata.")
    list_cmd.add_argument("--job-type", default=None, help="Optional job_type filter.")
    list_cmd.add_argument("--limit", type=int, default=50, help="Max records (1..200).")
    list_cmd.add_argument(
        "--operator-id",
        default=None,
        help="Optional operator ID assertion; must match TP_WORKER_OPERATOR_IDENTITY.",
    )

    replay_cmd = dlq_sub.add_parser(
        "replay",
        help="Atomically replay a DEAD_LETTER job back to PENDING with an audit event.",
    )
    replay_cmd.add_argument("job_id", help="UUID of the dead-lettered job.")
    replay_cmd.add_argument(
        "--reason",
        required=True,
        help="Mandatory sanitized operator reason recorded in audit_events.",
    )
    replay_cmd.add_argument(
        "--no-reset-attempts",
        action="store_true",
        help="Keep attempt_count and increment max_attempts instead of resetting to 0.",
    )
    replay_cmd.add_argument(
        "--operator-id",
        default=None,
        help="Optional operator ID assertion; must match TP_WORKER_OPERATOR_IDENTITY.",
    )

    discard_cmd = dlq_sub.add_parser(
        "discard",
        help="Atomically retire a DEAD_LETTER job to terminal DISCARDED with an audit event.",
    )
    discard_cmd.add_argument("job_id", help="UUID of the dead-lettered job.")
    discard_cmd.add_argument(
        "--reason",
        required=True,
        help="Mandatory sanitized operator reason recorded in audit_events.",
    )
    discard_cmd.add_argument(
        "--operator-id",
        default=None,
        help="Optional operator ID assertion; must match TP_WORKER_OPERATOR_IDENTITY.",
    )

    sched_parser = subparsers.add_parser(
        "schedules",
        help="Authorized, audited recurring schedule inspection and pause/enable controls.",
    )
    sched_sub = sched_parser.add_subparsers(dest="schedule_command", required=True)

    sched_list = sched_sub.add_parser("list", help="List canonical recurring worker schedules.")
    sched_list.add_argument(
        "--operator-id",
        default=None,
        help="Optional operator ID assertion; must match TP_WORKER_OPERATOR_IDENTITY.",
    )

    for action_name, help_text in (
        ("enable", "Enable a canonical recurring worker schedule with an audit event."),
        ("pause", "Pause a canonical recurring worker schedule cleanly with an audit event."),
    ):
        sc = sched_sub.add_parser(action_name, help=help_text)
        sc.add_argument("schedule_key", help="Canonical schedule_key to update.")
        sc.add_argument(
            "--reason",
            required=True,
            help="Mandatory sanitized operator reason recorded in audit_events.",
        )
        sc.add_argument(
            "--operator-id",
            default=None,
            help="Optional operator ID assertion; must match TP_WORKER_OPERATOR_IDENTITY.",
        )
    return parser


def _write_json_line(stream: TextIO, payload: dict[str, object]) -> None:
    stream.write(json.dumps(payload, sort_keys=True) + "\n")
    stream.flush()


async def run_worker_cli_async(
    argv: Sequence[str] | None = None,
    *,
    settings: WorkerSettings | None = None,
    clock: Clock | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Execute the worker daemon or audited DLQ CLI and return a process exit code."""
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr
    raw_args = list(argv) if argv is not None else list(sys.argv[1:])

    parser = _build_cli_parser()
    try:
        parsed = parser.parse_args(raw_args)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    if parsed.command in {None, "run"}:
        await _serve_worker(settings=settings)
        return 0

    if parsed.command not in {"dlq", "schedules"}:
        _write_json_line(err, {"code": "VALIDATION_ERROR", "detail": "Unsupported subcommand."})
        return 2

    try:
        resolved = settings if settings is not None else load_worker_settings()
    except SettingsValidationError:
        _write_json_line(
            err,
            {
                "code": "CONFIGURATION_ERROR",
                "detail": "Worker settings failed validation; check role and database settings.",
            },
        )
        return 2

    try:
        principal = resolve_cli_operator_principal(
            configured_operator_identity=resolved.worker_operator_identity,
            requested_operator_id=parsed.operator_id,
        )
        authorizer = WorkerOperatorPolicyAuthorizer(
            allowed_operators=resolved.worker_operator_allowlist,
        )
        if not resolved.database_enabled or resolved.database_url is None:
            raise AppError(
                code=ErrorCode.DEPENDENCY_UNAVAILABLE,
                detail="Worker CLI requires TP_DATABASE_ENABLED=true and TP_DATABASE_URL.",
            )
    except AppError as exc:
        _write_json_line(err, {"code": exc.code.value, "detail": exc.detail})
        return 2
    except ValueError as exc:
        _write_json_line(err, {"code": "VALIDATION_ERROR", "detail": str(exc)})
        return 2

    resolved_clock = clock if clock is not None else SystemUtcClock()
    db_engine = create_async_db_engine(
        resolved.database_url.get_secret_value(),
        pool_size=2,
        max_overflow=0,
        connect_timeout_seconds=resolved.db_connect_timeout_seconds,
    )
    try:
        await validate_worker_database_role(
            db_engine,
            expected_role=resolved.worker_db_role,
        )
        session_factory = create_session_factory(db_engine)
        audit_writer = AuditWriter(resolved_clock)

        if parsed.command == "schedules":
            if parsed.schedule_command == "list":
                schedules = await list_job_schedules(
                    session_factory,
                    principal=principal,
                    authorizer=authorizer,
                    clock=resolved_clock,
                )
                _write_json_line(
                    out,
                    {
                        "action": "worker.schedule.list",
                        "count": len(schedules),
                        "schedules": [item.to_safe_dict() for item in schedules],
                    },
                )
                return 0
            if parsed.schedule_command in {"enable", "pause"}:
                updated = await set_job_schedule_enabled(
                    session_factory,
                    schedule_key=str(parsed.schedule_key),
                    enabled=(parsed.schedule_command == "enable"),
                    principal=principal,
                    authorizer=authorizer,
                    audit_writer=audit_writer,
                    clock=resolved_clock,
                    reason=str(parsed.reason),
                )
                _write_json_line(
                    out,
                    {
                        "action": (
                            "worker.schedule.enabled"
                            if updated.enabled
                            else "worker.schedule.paused"
                        ),
                        **updated.to_safe_dict(),
                    },
                )
                return 0
            _write_json_line(
                err, {"code": "VALIDATION_ERROR", "detail": "Unsupported schedules command."}
            )
            return 2

        if parsed.dlq_command == "list":
            items = await list_dead_letter_jobs(
                session_factory,
                principal=principal,
                authorizer=authorizer,
                limit=parsed.limit,
                job_type=parsed.job_type,
            )
            _write_json_line(
                out,
                {
                    "action": "worker.job.list",
                    "count": len(items),
                    "jobs": [item.to_safe_dict() for item in items],
                },
            )
            return 0

        try:
            job_uuid = UUID(str(parsed.job_id))
        except ValueError:
            _write_json_line(
                err,
                {"code": "VALIDATION_ERROR", "detail": "job_id must be a valid UUID."},
            )
            return 2

        if parsed.dlq_command == "replay":
            replayed = await replay_dead_letter_job(
                session_factory,
                job_id=job_uuid,
                principal=principal,
                authorizer=authorizer,
                audit_writer=audit_writer,
                clock=resolved_clock,
                reason=str(parsed.reason),
                reset_attempts=not bool(parsed.no_reset_attempts),
            )
            _write_json_line(
                out,
                {
                    "action": "worker.job.dead_letter_replayed",
                    "job_id": str(replayed.id),
                    "job_type": replayed.job_type,
                    "status": replayed.status,
                    "attempt_count": replayed.attempt_count,
                    "max_attempts": replayed.max_attempts,
                },
            )
            return 0

        if parsed.dlq_command == "discard":
            discarded = await discard_dead_letter_job(
                session_factory,
                job_id=job_uuid,
                principal=principal,
                authorizer=authorizer,
                audit_writer=audit_writer,
                clock=resolved_clock,
                reason=str(parsed.reason),
            )
            _write_json_line(
                out,
                {
                    "action": "worker.job.dead_letter_discarded",
                    "job_id": str(discarded.id),
                    "job_type": discarded.job_type,
                    "status": discarded.status,
                    "resolved_at": (
                        discarded.resolved_at.isoformat()
                        if discarded.resolved_at is not None
                        else None
                    ),
                },
            )
            return 0

        _write_json_line(err, {"code": "VALIDATION_ERROR", "detail": "Unsupported dlq command."})
        return 2
    except AppError as exc:
        _write_json_line(err, {"code": exc.code.value, "detail": exc.detail})
        return 2
    except ValueError as exc:
        _write_json_line(err, {"code": "VALIDATION_ERROR", "detail": str(exc)})
        return 2
    except Exception:
        _write_json_line(
            err,
            {"code": "INTERNAL_ERROR", "detail": "Worker CLI operation failed."},
        )
        return 1
    finally:
        await db_engine.dispose()


def main(argv: Sequence[str] | None = None) -> int:
    """Run the TravelPartner background worker daemon or audited DLQ operator CLI."""
    loop_factory = selector_loop_factory if sys.platform == "win32" else None
    try:
        with asyncio.Runner(loop_factory=loop_factory) as runner:
            return runner.run(run_worker_cli_async(argv))
    except KeyboardInterrupt:
        return 0


__all__ = [
    "create_worker_runtime",
    "install_worker_signal_handlers",
    "main",
    "run_worker_cli_async",
]

if __name__ == "__main__":
    raise SystemExit(main())
