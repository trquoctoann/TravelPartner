from __future__ import annotations

import asyncio
import importlib
import io
import json
import logging
import socket
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

from travel_partner.bootstrap.app import AppResources, create_app
from travel_partner.bootstrap.config import (
    AuthAlgorithm,
    Environment,
    StorageProvider,
    load_app_settings,
)
from travel_partner.core.ports import UnwiredReadinessChecker
from travel_partner.platform.observability import (
    JsonLogFormatter,
    bind_request_context,
    get_correlation_id,
    get_request_id,
    log_event,
    reset_request_context,
)


def test_import_main_and_create_app_have_no_io_or_cloud_side_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fail_if_called(*args: object, **kwargs: object) -> httpx.AsyncClient:
        raise AssertionError("HTTP client factory must not execute before lifespan startup.")

    nonexistent_root = tmp_path / "never-created"
    main_module = importlib.import_module("travel_partner.main")
    assert hasattr(main_module, "create_app")

    settings = load_app_settings(env_file=None, storage_local_root=nonexistent_root)
    app = create_app(settings, http_client_factory=_fail_if_called)

    assert app.state.resources is None
    assert not nonexistent_root.exists()
    schema = app.openapi()
    assert schema["info"]["title"] == "TravelPartner API"


async def test_lifespan_initializes_and_closes_resources_without_leaks() -> None:
    settings = load_app_settings(
        env_file=None,
        http_connect_timeout_seconds=1.5,
        http_read_timeout_seconds=4.5,
    )
    app = create_app(settings)
    assert app.state.resources is None

    captured: AppResources | None = None
    async with app.router.lifespan_context(app):
        resources = app.state.resources
        assert isinstance(resources, AppResources)
        captured = resources
        assert resources.closed is False
        assert resources.http_client.is_closed is False
        assert resources.http_client.timeout.connect == 1.5
        assert resources.http_client.timeout.read == 4.5
        assert isinstance(resources.readiness_checker, UnwiredReadinessChecker)

    assert captured is not None
    assert captured.closed is True
    assert captured.http_client.is_closed is True
    assert app.state.resources is None


async def test_lifespan_closes_resources_even_when_runtime_raises() -> None:
    settings = load_app_settings(env_file=None)
    app = create_app(settings)
    captured: AppResources | None = None

    with pytest.raises(RuntimeError, match="boom"):
        async with app.router.lifespan_context(app):
            captured = app.state.resources
            raise RuntimeError("boom")

    assert captured is not None
    assert captured.closed is True
    assert captured.http_client.is_closed is True
    assert app.state.resources is None


async def test_startup_logs_are_structured_json_and_redact_secrets() -> None:
    db_secret = "lifespan-db-secret-999"
    supa_secret = "lifespan-supabase-key-888"
    settings = load_app_settings(
        env_file=None,
        environment=Environment.PRODUCTION,
        debug=False,
        trusted_hosts=("api.travelpartner.example",),
        database_enabled=True,
        database_url=f"postgresql+psycopg://app_role:{db_secret}@db.internal:5432/travel",
        auth_enabled=True,
        auth_issuer="https://auth.travelpartner.example",
        auth_audience=("travel-partner-api",),
        auth_jwks_url="https://auth.travelpartner.example/.well-known/jwks.json",
        auth_algorithms=(AuthAlgorithm.ES256,),
        storage_provider=StorageProvider.SUPABASE,
        supabase_url="https://project.supabase.co",
        supabase_storage_bucket="vault-private",
        supabase_storage_key=supa_secret,
    )

    app = create_app(settings)
    assert app.docs_url is None
    assert app.openapi_url is None
    # OpenAPI schema generation remains available offline even when docs routes are disabled.
    assert app.openapi()["info"]["title"] == "TravelPartner API"

    stream = io.StringIO()
    logger = logging.getLogger("travel_partner")
    capture_handler = logging.StreamHandler(stream)
    capture_handler.setFormatter(JsonLogFormatter(service="travel-partner-api", environment="prod"))
    logger.addHandler(capture_handler)
    try:
        async with app.router.lifespan_context(app):
            pass
    finally:
        logger.removeHandler(capture_handler)

    lines = [line for line in stream.getvalue().splitlines() if line.strip()]
    assert len(lines) >= 2
    parsed = [json.loads(line) for line in lines]
    events = [entry["event"] for entry in parsed]
    assert "app.started" in events
    assert "app.stopped" in events

    raw_output = stream.getvalue()
    assert db_secret not in raw_output
    assert supa_secret not in raw_output


def test_log_event_enforces_field_allowlist_and_context_reset() -> None:
    stream = io.StringIO()
    logger = logging.getLogger("travel_partner.test_allowlist")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonLogFormatter(service="travel-partner-api", environment="local"))
    logger.addHandler(handler)
    try:
        tokens = bind_request_context(request_id="req-123", correlation_id="corr-456")
        try:
            log_event(
                logger,
                logging.INFO,
                "test.event",
                method="GET",
                authorization="Bearer secret-jwt-value",
                booking_code="PNR-SECRET",
            )
        finally:
            reset_request_context(tokens)
    finally:
        logger.removeHandler(handler)

    assert get_request_id() is None
    assert get_correlation_id() is None

    entry = json.loads(stream.getvalue().strip())
    assert entry["event"] == "test.event"
    assert entry["request_id"] == "req-123"
    assert entry["correlation_id"] == "corr-456"
    assert entry["method"] == "GET"
    assert "authorization" not in entry
    assert "booking_code" not in entry
    assert "secret-jwt-value" not in stream.getvalue()
    assert "PNR-SECRET" not in stream.getvalue()


def test_uvicorn_startup_wires_proxy_trust_and_disables_forwarded_headers_when_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from travel_partner import main as main_module

    empty_proxy_settings = load_app_settings(env_file=None, trusted_proxy_cidrs=())
    disabled_kwargs = main_module.build_uvicorn_kwargs(empty_proxy_settings)
    assert disabled_kwargs["proxy_headers"] is False
    assert disabled_kwargs["forwarded_allow_ips"] == []
    assert disabled_kwargs["access_log"] is False

    configured_settings = load_app_settings(
        env_file=None,
        http_host="0.0.0.0",  # noqa: S104
        http_port=9000,
        trusted_proxy_cidrs=("10.0.0.0/8", "fd00::/8"),
    )
    enabled_kwargs = main_module.build_uvicorn_kwargs(configured_settings)
    assert enabled_kwargs["host"] == "0.0.0.0"  # noqa: S104
    assert enabled_kwargs["port"] == 9000
    assert enabled_kwargs["proxy_headers"] is True
    assert enabled_kwargs["forwarded_allow_ips"] == ["10.0.0.0/8", "fd00::/8"]

    captured_call: dict[str, object] = {}

    def _fake_uvicorn_run(app_target: str, **kwargs: object) -> None:
        captured_call["app_target"] = app_target
        captured_call["kwargs"] = kwargs

    monkeypatch.setattr(main_module, "load_app_settings", lambda: configured_settings)
    monkeypatch.setattr(uvicorn, "run", _fake_uvicorn_run)
    main_module.main()

    assert captured_call["app_target"] == "travel_partner.main:create_app"
    assert captured_call["kwargs"] == enabled_kwargs


def test_uvicorn_real_server_boots_and_serves_health_through_loop_factory() -> None:
    from travel_partner import main as main_module

    settings = load_app_settings(env_file=None, http_host="127.0.0.1", http_port=8000)
    kwargs = main_module.build_uvicorn_kwargs(settings)
    config = uvicorn.Config("travel_partner.main:create_app", **kwargs)

    loop_factory = config.get_loop_factory()
    if sys.platform == "win32":
        assert loop_factory is not None
        created_loop = loop_factory()
        try:
            assert isinstance(created_loop, asyncio.SelectorEventLoop)
        finally:
            created_loop.close()

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    sock.listen(16)
    port = sock.getsockname()[1]

    server = uvicorn.Server(config)
    thread_errors: list[BaseException] = []

    def _run_server() -> None:
        try:
            server.run(sockets=[sock])
        except BaseException as exc:  # pragma: no cover - surfaced in main thread assertion
            thread_errors.append(exc)

    thread = threading.Thread(target=_run_server, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5.0
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not thread_errors, f"Uvicorn server failed on startup: {thread_errors!r}"
        assert server.started, "Uvicorn server did not become ready within timeout."

        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=2.0) as client:
            live = client.get("/health/live")
            ready = client.get("/health/ready")

        assert live.status_code == 200
        assert live.json() == {"status": "alive"}
        assert ready.status_code == 503
        assert ready.json()["code"] == "READINESS_UNWIRED"
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
        sock.close()

    assert not thread_errors, f"Uvicorn server raised during shutdown: {thread_errors!r}"
    assert not thread.is_alive()
