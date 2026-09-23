from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from typing import Any

import uvicorn

from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import AppSettings, load_app_settings


def selector_loop_factory(use_subprocess: bool = False) -> Callable[[], asyncio.AbstractEventLoop]:
    """Return SelectorEventLoop on Windows for psycopg async compatibility."""
    _ = use_subprocess
    return asyncio.SelectorEventLoop


def build_uvicorn_kwargs(settings: AppSettings) -> dict[str, Any]:
    """Translate validated AppSettings into Uvicorn runtime options including proxy trust."""
    forwarded_allow_ips = [str(network) for network in settings.trusted_proxy_cidrs]
    kwargs: dict[str, Any] = {
        "factory": True,
        "host": settings.http_host,
        "port": settings.http_port,
        "access_log": False,
        # Disable forwarded header parsing when no trusted proxy CIDRs are configured so Uvicorn
        # cannot fall back to trusting loopback or ambient FORWARDED_ALLOW_IPS.
        "proxy_headers": bool(forwarded_allow_ips),
        "forwarded_allow_ips": forwarded_allow_ips,
    }
    if sys.platform == "win32":
        kwargs["loop"] = selector_loop_factory
    return kwargs


def main() -> None:
    """Run the API server process; event-loop selection stays isolated in the entry point."""
    settings = load_app_settings()
    uvicorn.run("travel_partner.main:create_app", **build_uvicorn_kwargs(settings))


__all__ = ["build_uvicorn_kwargs", "create_app", "main", "selector_loop_factory"]

if __name__ == "__main__":
    main()
