from __future__ import annotations

import hashlib
import io
import json
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from prometheus_client.parser import text_string_to_metric_families
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError

from travel_partner.bootstrap.app import create_app
from travel_partner.bootstrap.config import StorageProvider, load_app_settings
from travel_partner.platform.database import DatabaseReadinessChecker
from travel_partner.platform.metrics import HTTP_LATENCY_BUCKETS, ApiMetrics, WorkerMetrics
from travel_partner.platform.observability import (
    JsonLogFormatter,
    SafeJsonStreamHandler,
    SafeRotatingJsonFileHandler,
    close_log_file_handlers,
    log_event,
)


def _capture_json_logs() -> tuple[io.StringIO, logging.Handler]:
    stream = io.StringIO()
    logger = logging.getLogger("travel_partner")
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonLogFormatter(service="travel-partner-api", environment="local"))
    logger.addHandler(handler)
    return stream, handler


def _parse_metrics(text: str) -> dict[str, list[Any]]:
    parsed: dict[str, list[Any]] = {}
    for family in text_string_to_metric_families(text):
        parsed[family.name] = list(family.samples)
    return parsed


def _sample_value(
    metrics: dict[str, list[Any]],
    family_name: str,
    sample_name: str,
    labels: dict[str, str],
) -> float:
    for sample in metrics.get(family_name, ()):
        if sample.name == sample_name and sample.labels == labels:
            return float(sample.value)
    raise AssertionError(f"Metric sample {sample_name}{labels} not found in {family_name}")


async def _chunks(data: bytes) -> AsyncIterator[bytes]:
    yield data


async def test_api_metrics_contract_obs01_cardinality_and_registry_isolation(
    tmp_path: Path,
) -> None:
    settings = load_app_settings(
        env_file=None,
        metrics_enabled=True,
        storage_provider=StorageProvider.LOCAL,
        storage_local_root=tmp_path / "metrics-storage",
    )
    app = create_app(settings)
    other_app = create_app(settings)

    @app.get("/_test/trips/{trip_id}")
    async def get_trip_probe(trip_id: str) -> dict[str, str]:
        return {"seen": trip_id}

    @app.get("/_test/boom")
    async def boom_probe() -> dict[str, str]:
        raise RuntimeError("boom-secret-postgres://u:pass@host/db")

    # /metrics must never appear in the public OpenAPI contract.
    assert "/metrics" not in app.openapi()["paths"]

    stream, handler = _capture_json_logs()
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            # Parameterized route requests with distinct high-cardinality IDs share one template.
            r1 = await client.get("/_test/trips/trip-secret-id-001")
            r2 = await client.get("/_test/trips/trip-secret-id-002")
            r_not_found = await client.get("/does-not-exist/user-999")
            r_unusual_method = await client.request("PURGE", "/does-not-exist/purge-123")
            r_boom = await client.get("/_test/boom")

            assert r1.status_code == 200
            assert r2.status_code == 200
            assert r_not_found.status_code == 404
            assert r_unusual_method.status_code == 404
            assert r_boom.status_code == 500
            assert r1.headers.get("X-Request-ID")

            # Exercise wired storage adapter so provider_requests_* metrics increment.
            payload = b"metrics-storage-payload"
            digest = hashlib.sha256(payload).hexdigest()
            stored = await app.state.object_storage.put(
                object_key="v1/metrics-probe-doc",
                stream=_chunks(payload),
                expected_size=len(payload),
                expected_sha256=digest,
                content_type="application/pdf",
            )
            await app.state.object_storage.stat(stored.locator)

            scrape = await client.get("/metrics")
            assert scrape.status_code == 200
            assert scrape.headers["cache-control"] == "no-store"
            assert "text/plain" in scrape.headers["content-type"]

            body = scrape.text
            # High-cardinality raw IDs must NEVER appear in /metrics output.
            assert "trip-secret-id-001" not in body
            assert "trip-secret-id-002" not in body
            assert "user-999" not in body
            assert "purge-123" not in body
            assert "v1/metrics-probe-doc" not in body

            parsed = _parse_metrics(body)
            assert (
                _sample_value(
                    parsed,
                    "http_requests",
                    "http_requests_total",
                    {"method": "GET", "route": "/_test/trips/{trip_id}", "status_code": "200"},
                )
                == 2.0
            )
            assert (
                _sample_value(
                    parsed,
                    "http_requests",
                    "http_requests_total",
                    {"method": "GET", "route": "unmatched", "status_code": "404"},
                )
                == 1.0
            )
            assert (
                _sample_value(
                    parsed,
                    "http_requests",
                    "http_requests_total",
                    {"method": "other", "route": "unmatched", "status_code": "404"},
                )
                == 1.0
            )
            assert (
                _sample_value(
                    parsed,
                    "http_requests",
                    "http_requests_total",
                    {"method": "GET", "route": "/_test/boom", "status_code": "500"},
                )
                == 1.0
            )
            assert (
                _sample_value(
                    parsed,
                    "http_request_duration_seconds",
                    "http_request_duration_seconds_count",
                    {"method": "GET", "route": "/_test/trips/{trip_id}"},
                )
                == 2.0
            )

            # Verify exact spec latency histogram bucket boundaries.
            bucket_les = {
                sample.labels["le"]
                for sample in parsed["http_request_duration_seconds"]
                if sample.name == "http_request_duration_seconds_bucket"
                and sample.labels["route"] == "/_test/trips/{trip_id}"
            }
            expected_les = {str(b) for b in HTTP_LATENCY_BUCKETS} | {"+Inf"}
            assert bucket_les == expected_les

            # In-progress gauges return cleanly to 0 for finished routes (even after 500 error).
            assert (
                _sample_value(
                    parsed,
                    "http_requests_in_progress",
                    "http_requests_in_progress",
                    {"method": "GET", "route": "/_test/trips/{trip_id}"},
                )
                == 0.0
            )
            assert (
                _sample_value(
                    parsed,
                    "http_requests_in_progress",
                    "http_requests_in_progress",
                    {"method": "GET", "route": "/_test/boom"},
                )
                == 0.0
            )

            # Classified application errors recorded cleanly.
            assert (
                _sample_value(
                    parsed,
                    "application_errors",
                    "application_errors_total",
                    {"component": "api", "error_code": "INTERNAL_ERROR"},
                )
                == 1.0
            )
            assert (
                _sample_value(
                    parsed,
                    "application_errors",
                    "application_errors_total",
                    {"component": "api", "error_code": "NOT_FOUND"},
                )
                == 2.0
            )

            # Provider metrics recorded for storage adapter operations.
            assert (
                _sample_value(
                    parsed,
                    "provider_requests",
                    "provider_requests_total",
                    {"provider": "local", "operation": "put", "outcome": "success"},
                )
                == 1.0
            )
            assert (
                _sample_value(
                    parsed,
                    "provider_request_duration_seconds",
                    "provider_request_duration_seconds_count",
                    {"provider": "local", "operation": "stat"},
                )
                == 1.0
            )

            # Isolated second FastAPI app must have an independent registry with zero cross-talk.
            other_payload, _ = other_app.state.metrics.render_prometheus()
            other_parsed = _parse_metrics(other_payload.decode("utf-8"))
            assert other_parsed.get("http_requests", []) == []

        # OBS-01: Each request emitted exactly one completion log with request_id & route template.
        completion_logs = [
            json.loads(line)
            for line in stream.getvalue().splitlines()
            if line.strip() and json.loads(line).get("event") == "http.request_completed"
        ]
        trip_logs = [
            entry for entry in completion_logs if entry.get("route") == "/_test/trips/{trip_id}"
        ]
        assert len(trip_logs) == 2
        assert {entry["request_id"] for entry in trip_logs} == {
            r1.headers["X-Request-ID"],
            r2.headers["X-Request-ID"],
        }
    finally:
        logging.getLogger("travel_partner").removeHandler(handler)


async def test_metrics_endpoint_returns_404_when_disabled() -> None:
    app = create_app(load_app_settings(env_file=None, metrics_enabled=False))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    ) as client:
        response = await client.get("/metrics")
        assert response.status_code == 404


async def test_obs03_sensitive_inputs_and_exceptions_are_redacted_from_logs_and_metrics() -> None:
    app = create_app(load_app_settings(env_file=None, metrics_enabled=True))
    secret_jwt = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ1c2VyLTQ1NiJ9.secretSig999"
    secret_cookie = "session=COOKIE_SECRET_999"
    secret_signed_sig = "AMZ_SIG_SECRET_777"
    secret_booking = "PNR_BOOKING_SECRET_888"
    secret_passport = "PASSPORT_VN_99887766"
    secret_dsn = "postgresql+psycopg://tp_app:DB_PASS_SECRET_555@127.0.0.1:5432/travel_partner"

    @app.post("/_test/sensitive-crash")
    async def sensitive_crash_probe() -> dict[str, str]:
        raise RuntimeError(
            f"Upstream error Bearer {secret_jwt} dsn={secret_dsn} "
            f"booking={secret_booking} passport={secret_passport}"
        )

    stream, handler = _capture_json_logs()
    logger = logging.getLogger("travel_partner.test_redaction")
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            resp = await client.post(
                f"/_test/sensitive-crash?X-Amz-Signature={secret_signed_sig}&token=TOK_999",
                headers={
                    "Authorization": f"Bearer {secret_jwt}",
                    "Cookie": secret_cookie,
                },
                json={"booking_code": secret_booking, "passport_number": secret_passport},
            )
            assert resp.status_code == 500

            # Also verify direct unstructured logger calls with secrets + exc_info are scrubbed.
            try:
                raise ValueError(f"leaked {secret_dsn} Bearer {secret_jwt}")
            except ValueError:
                logger.exception(
                    "Direct message with Bearer %s and ?X-Amz-Signature=%s",
                    secret_jwt,
                    secret_signed_sig,
                )
            log_event(
                logger,
                logging.INFO,
                "config.probe",
                config_summary={
                    "database_url_configured": True,
                    "api_secret": "RAW_API_SECRET_111",
                    "safe_env": "local",
                },
            )

            scrape = await client.get("/metrics")
            assert scrape.status_code == 200
            combined = stream.getvalue() + "\n" + scrape.text

            for forbidden in (
                secret_jwt,
                secret_cookie,
                secret_signed_sig,
                secret_booking,
                secret_passport,
                secret_dsn,
                "DB_PASS_SECRET_555",
                "TOK_999",
                "RAW_API_SECRET_111",
            ):
                assert forbidden not in combined

            # Verify every emitted line is valid single-line JSON and only keeps exception_type.
            parsed_lines = [json.loads(line) for line in stream.getvalue().splitlines() if line]
            assert any(entry.get("exception_type") == "ValueError" for entry in parsed_lines)
            summary_entries = [
                entry for entry in parsed_lines if entry.get("event") == "config.probe"
            ]
            assert summary_entries[0]["config_summary"]["api_secret"] == "***REDACTED***"
            assert summary_entries[0]["config_summary"]["database_url_configured"] is True

        # Noisy SDK / HTTP / SQL loggers must be suppressed to >= WARNING by default.
        for noisy_name in ("boto3", "botocore", "httpx", "httpcore", "sqlalchemy.engine"):
            assert logging.getLogger(noisy_name).level >= logging.WARNING
    finally:
        logging.getLogger("travel_partner").removeHandler(handler)


async def test_db_pool_timeout_increments_db_pool_timeouts_total() -> None:
    metrics = ApiMetrics()

    class _TimeoutEngine:
        def connect(self) -> Any:
            raise SQLAlchemyTimeoutError("QueuePool limit overflow reached")

    checker = DatabaseReadinessChecker(
        engine=_TimeoutEngine(),  # type: ignore[arg-type]
        compatible_revisions=frozenset({"20261025_0002"}),
        timeout_seconds=1.0,
        on_pool_timeout=lambda: metrics.record_db_pool_timeout(pool="runtime"),
    )
    status = await checker.check()
    assert status.ready is False

    payload, _ = metrics.render_prometheus()
    parsed = _parse_metrics(payload.decode("utf-8"))
    assert (
        _sample_value(
            parsed,
            "db_pool_timeouts",
            "db_pool_timeouts_total",
            {"pool": "runtime"},
        )
        == 1.0
    )


def test_worker_metrics_collapses_unbounded_and_unsafe_types_preserving_sum_and_max_age() -> None:
    now = datetime(2026, 11, 17, 12, 0, 0, tzinfo=UTC)
    wm = WorkerMetrics(allowed_event_types=("trip.created",), allowed_job_types=("trip.notify",))
    wm.update_outbox_snapshot(
        [
            ("trip.created", 2, now - timedelta(seconds=15)),
            ("unknown.alpha", 3, now - timedelta(seconds=40)),
            ("unknown/unsafe space", 4, now - timedelta(seconds=95)),
        ],
        now=now,
    )
    parsed = _parse_metrics(wm.render_prometheus()[0].decode("utf-8"))
    assert (
        _sample_value(
            parsed,
            "outbox_pending_messages",
            "outbox_pending_messages",
            {"event_type": "trip.created"},
        )
        == 2.0
    )
    assert (
        _sample_value(
            parsed,
            "outbox_pending_messages",
            "outbox_pending_messages",
            {"event_type": "other"},
        )
        == 7.0
    )
    assert (
        _sample_value(
            parsed,
            "outbox_oldest_undispatched_age_seconds",
            "outbox_oldest_undispatched_age_seconds",
            {"event_type": "other"},
        )
        == 95.0
    )


async def test_metrics_accepts_prometheus_host_docker_internal_scrape_target() -> None:
    app = create_app(load_app_settings(env_file=None, metrics_enabled=True))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://host.docker.internal:8000",
    ) as client:
        response = await client.get("/metrics")
        assert response.status_code == 200
        assert "http_requests_total" in response.text or "db_pool_connections" in response.text


async def test_rotating_jsonl_file_sink_rotates_redacts_and_survives_disk_full(
    tmp_path: Path,
    monkeypatch: Any,
    capsys: Any,
) -> None:
    log_file = tmp_path / "logs" / "api.jsonl"
    settings = load_app_settings(
        env_file=None,
        log_file_path=log_file,
        log_file_max_bytes=1024,
        log_file_backup_count=3,
    )
    app = create_app(settings)
    # Pure app creation must NOT create log directories or files prematurely.
    assert not log_file.exists()
    assert not log_file.parent.exists()

    monkeypatch.setattr(logging, "raiseExceptions", True)
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            for idx in range(6):
                resp = await client.get(
                    f"/health/live?token=SECRET_QUERY_{idx}",
                    headers={"Authorization": "Bearer eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxIn0.sig"},
                )
                assert resp.status_code == 200

            # Fail actual underlying stream.write() on the live file handler to exercise
            # RotatingFileHandler.emit -> handleError() with logging.raiseExceptions=True.
            pkg_logger = logging.getLogger("travel_partner")
            file_handlers = [
                h for h in pkg_logger.handlers if isinstance(h, SafeRotatingJsonFileHandler)
            ]
            assert len(file_handlers) == 1
            file_handler = file_handlers[0]
            assert file_handler.stream is not None
            original_stream = file_handler.stream

            class _FailingWriteStream:
                def seek(self, _offset: int, _whence: int = 0) -> int:
                    return 0

                def tell(self) -> int:
                    return 0

                def write(self, _data: str) -> int:
                    raise OSError(28, "No space left on device")

                def flush(self) -> None:
                    raise OSError(28, "No space left on device")

                def close(self) -> None:
                    return None

            file_handler.stream = _FailingWriteStream()  # type: ignore[assignment]
            try:
                pkg_logger.error(
                    "File write failure diagnostic Bearer %s",
                    "BEARER_WRITE_FAIL_SECRET_002",
                )
                assert file_handler.stream is None
            finally:
                original_stream.close()

            # Verify handler recovers cleanly on the next HTTP request after stream reset.
            resp_recovered = await client.get("/health/live")
            assert resp_recovered.status_code == 200
            assert file_handler.stream is not None

        captured = capsys.readouterr()
        assert "BEARER_WRITE_FAIL_SECRET_002" not in captured.err
        assert "BEARER_WRITE_FAIL_SECRET_002" not in captured.out
        assert "Arguments:" not in captured.err

        assert log_file.exists()
        assert b"\r\n" not in log_file.read_bytes()
        rotated_1 = log_file.parent / "api.jsonl.1"
        rotated_2 = log_file.parent / "api.jsonl.2"
        assert rotated_1.exists()

        combined = "\n".join(
            p.read_text(encoding="utf-8") for p in (rotated_2, rotated_1, log_file) if p.exists()
        )
        assert "SECRET_QUERY_" not in combined
        assert "eyJhbGciOiJSUzI1NiJ9" not in combined
        assert "BEARER_WRITE_FAIL_SECRET_002" not in combined
        parsed_events = [json.loads(line) for line in combined.splitlines() if line.strip()]
        assert any(entry.get("event") == "app.started" for entry in parsed_events)
        assert any(entry.get("event") == "http.request_completed" for entry in parsed_events)
        assert all(entry.get("service") == "travel-partner-api" for entry in parsed_events)
    finally:
        close_log_file_handlers()


def test_real_file_open_and_stdout_write_failures_never_leak_raw_args_on_stderr(
    tmp_path: Path,
    monkeypatch: Any,
    capsys: Any,
) -> None:
    monkeypatch.setattr(logging, "raiseExceptions", True)

    # 1. Real OS file-open failure: target path is an existing directory (no emit monkeypatch).
    dir_as_file = tmp_path / "already-a-directory"
    dir_as_file.mkdir()
    file_handler = SafeRotatingJsonFileHandler(
        dir_as_file,
        max_bytes=1024,
        backup_count=2,
    )
    file_handler.setFormatter(JsonLogFormatter(service="travel-partner-api", environment="local"))

    test_logger = logging.getLogger("travel_partner.test_open_fail")
    test_logger.propagate = False
    test_logger.setLevel(logging.INFO)
    test_logger.addHandler(file_handler)

    # 2. Failing stdout stream handler must also never leak raw args via handleError().
    class _FailingStdout:
        def write(self, _data: str) -> int:
            raise OSError(32, "Broken pipe")

        def flush(self) -> None:
            return None

    stream_handler = SafeJsonStreamHandler(_FailingStdout())
    stream_handler.setFormatter(JsonLogFormatter(service="travel-partner-api", environment="local"))
    test_logger.addHandler(stream_handler)

    try:
        test_logger.error(
            "Sensitive auth failure Bearer %s",
            "BEARER_OPEN_FAIL_SECRET_999",
        )
    finally:
        test_logger.removeHandler(file_handler)
        test_logger.removeHandler(stream_handler)
        file_handler.close()
        stream_handler.close()

    captured = capsys.readouterr()
    assert "BEARER_OPEN_FAIL_SECRET_999" not in captured.err
    assert "BEARER_OPEN_FAIL_SECRET_999" not in captured.out
    assert "Message:" not in captured.err
    assert "Arguments:" not in captured.err
