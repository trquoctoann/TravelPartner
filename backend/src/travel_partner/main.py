from __future__ import annotations

import asyncio
import sys

import uvicorn

from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import load_app_settings


def main() -> None:
    """Run the API server process; event-loop policy stays isolated in the entry point."""
    if sys.platform == "win32":
        # Psycopg async on Windows requires selector loop compatibility at process startup.
        selector_policy = getattr(asyncio, "WindowsSelectorEventLoopPolicy", None)
        if selector_policy is not None:
            asyncio.set_event_loop_policy(selector_policy())

    settings = load_app_settings()
    uvicorn.run(
        "travel_partner.main:create_app",
        factory=True,
        host=settings.http_host,
        port=settings.http_port,
        access_log=False,
    )


__all__ = ["create_app", "main"]

if __name__ == "__main__":
    main()
