from __future__ import annotations

import asyncio
import contextlib
import signal
import sys

from travel_partner.bootstrap.config import load_worker_settings
from travel_partner.bootstrap.worker import create_worker_runtime
from travel_partner.main import selector_loop_factory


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


async def _serve_worker() -> None:
    settings = load_worker_settings()
    runtime = create_worker_runtime(settings)
    stop_event = asyncio.Event()
    install_worker_signal_handlers(asyncio.get_running_loop(), stop_event)
    await runtime.run_forever(stop_event=stop_event)


def main() -> None:
    """Run the standalone TravelPartner background worker process."""
    loop_factory = selector_loop_factory if sys.platform == "win32" else None
    try:
        with asyncio.Runner(loop_factory=loop_factory) as runner:
            runner.run(_serve_worker())
    except KeyboardInterrupt:
        return


__all__ = ["create_worker_runtime", "install_worker_signal_handlers", "main"]

if __name__ == "__main__":
    main()
