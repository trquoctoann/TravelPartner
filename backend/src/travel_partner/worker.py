from __future__ import annotations

import asyncio
import contextlib
import signal
import sys

from travel_partner.bootstrap.config import load_worker_settings
from travel_partner.bootstrap.worker import create_worker_runtime
from travel_partner.main import selector_loop_factory


async def _serve_worker() -> None:
    settings = load_worker_settings()
    runtime = create_worker_runtime(settings)
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        # Windows SelectorEventLoop relies on KeyboardInterrupt for SIGINT.
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop_event.set)

    await runtime.run_forever(stop_event=stop_event)


def main() -> None:
    """Run the standalone TravelPartner background worker process."""
    loop_factory = selector_loop_factory if sys.platform == "win32" else None
    try:
        with asyncio.Runner(loop_factory=loop_factory) as runner:
            runner.run(_serve_worker())
    except KeyboardInterrupt:
        return


__all__ = ["create_worker_runtime", "main"]

if __name__ == "__main__":
    main()
