from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
POSTGRES_INIT_DIR = REPO_ROOT / "infra" / "postgres" / "init"
ALLOY_CONFIG_PATH = REPO_ROOT / "infra" / "observability" / "alloy" / "config.alloy"
LOKI_CONFIG_PATH = REPO_ROOT / "infra" / "observability" / "loki" / "loki-config.yml"

POSTGRES_IMAGE = "postgis/postgis:17-3.5-alpine"
LOKI_IMAGE = "grafana/loki:3.4.2"
ALLOY_IMAGE = "grafana/alloy:v1.7.5"

# Local-only smoke credentials matching infra/postgres/init/01-roles.sql.
_POSTGRES_SUPERUSER_PASSWORD = "postgres_smoke_only"  # noqa: S105
_MIGRATOR_DSN = (
    "postgresql+psycopg://tp_migrator:tp_migrator_local_dev@postgres:5432/travel_partner"
)
_APP_DSN = "postgresql+psycopg://tp_app:tp_app_local_dev@postgres:5432/travel_partner"
_WORKER_DSN = "postgresql+psycopg://tp_worker:tp_worker_local_dev@postgres:5432/travel_partner"
_FORBIDDEN_LOG_SECRETS = (
    "tp_app_local_dev",
    "tp_migrator_local_dev",
    "tp_worker_local_dev",
    _POSTGRES_SUPERUSER_PASSWORD,
)
_HARDENED_RUN_FLAGS: tuple[str, ...] = (
    "--read-only",
    "--cap-drop",
    "ALL",
    "--security-opt",
    "no-new-privileges:true",
    "--tmpfs",
    "/tmp:rw,noexec,nosuid,size=64m",  # noqa: S108
)

_IMAGE_HYGIENE_PROBE = """
import asyncio
import hashlib
import importlib.util
import os
import pathlib
import shutil
import sys

from travel_partner.platform.schema_manifest import load_schema_manifest
from travel_partner.platform.storage.local import LocalObjectStorage

assert os.getuid() == 10001 and os.getgid() == 10001, (os.getuid(), os.getgid())
assert sys.version_info[:2] == (3, 14), sys.version_info
assert sys._is_gil_enabled() is True
manifest = load_schema_manifest()
assert manifest.compatible_revisions, "Schema manifest must list compatible revisions"
app_entries = sorted(p.name for p in pathlib.Path("/app").iterdir())
assert app_entries == [".venv", "alembic.ini", "migrations"], (
    f"Unexpected /app entries: {app_entries}"
)
forbidden_roots = (
    "/app/docs",
    "/app/.local",
    "/app/.env",
    "/app/.git",
    "/app/tests",
    "/docs",
    "/.local",
)
for forbidden_root in forbidden_roots:
    assert not pathlib.Path(forbidden_root).exists(), f"Forbidden path present: {forbidden_root}"
for dev_module in ("pytest", "mypy", "ruff"):
    assert importlib.util.find_spec(dev_module) is None, f"Dev package installed: {dev_module}"
assert shutil.which("uv") is None, "Build tool uv must not be present in runtime image"
for binary in ("travel-partner-api", "travel-partner-worker", "alembic"):
    assert shutil.which(binary) is not None, f"Missing entrypoint binary: {binary}"
assert not os.access("/app", os.W_OK), "/app must not be writable by non-root runtime user"

async def verify_local_storage() -> None:
    payload = b"travel-partner-container-smoke-payload"
    digest = hashlib.sha256(payload).hexdigest()
    storage = LocalObjectStorage(root_dir=pathlib.Path("/var/lib/travel-partner/objects"))

    async def chunks():
        yield payload

    stored = await storage.put(
        object_key="smoke/v1/probe-object",
        stream=chunks(),
        expected_size=len(payload),
        expected_sha256=digest,
        content_type="application/octet-stream",
    )
    stat = await storage.stat(stored.locator)
    assert stat.byte_size == len(payload)
    downloaded = await storage.download(
        stored.locator,
        expected_size=len(payload),
        expected_sha256=digest,
    )
    body = b"".join([chunk async for chunk in downloaded.chunks])
    assert body == payload
    await storage.delete(
        stored.locator,
        expected_object_key="smoke/v1/probe-object",
        expected_size=len(payload),
        expected_sha256=digest,
    )
    await storage.close()

asyncio.run(verify_local_storage())
print("IMAGE_HYGIENE_OK", sys.version.split()[0], sorted(manifest.compatible_revisions))
"""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def _docker_bin() -> str:
    binary = shutil.which("docker")
    if binary is None:
        raise RuntimeError("Docker CLI not found in PATH.")
    return binary


def _run_docker(
    docker_bin: str,
    args: list[str],
    *,
    check: bool = True,
    capture_output: bool = True,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(  # noqa: S603
        [docker_bin, *args],
        check=False,
        capture_output=capture_output,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and result.returncode != 0:
        detail = (
            f"Docker command failed (exit={result.returncode}): docker {' '.join(args[:4])}\n"
            f"stdout:\n{result.stdout or ''}\nstderr:\n{result.stderr or ''}"
        )
        raise RuntimeError(detail)
    return result


def _published_loopback_port(docker_bin: str, container: str, internal_port: str) -> int:
    result = _run_docker(docker_bin, ["port", container, internal_port])
    first_line = result.stdout.strip().splitlines()[0].strip()
    _, _, port_text = first_line.rpartition(":")
    return int(port_text)


def _http_get(url: str, *, host_header: str | None = None) -> tuple[int, dict[str, str], bytes]:
    headers = {"Host": host_header} if host_header is not None else {}
    request = urllib.request.Request(url, headers=headers)  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=3) as response:  # noqa: S310
            return (
                int(response.status),
                {k.lower(): v for k, v in response.headers.items()},
                response.read(),
            )
    except urllib.error.HTTPError as exc:
        body = exc.read()
        return (
            int(exc.code),
            {k.lower(): v for k, v in exc.headers.items()},
            body,
        )


def _wait_for_postgres_roles(
    docker_bin: str,
    container: str,
    *,
    timeout_seconds: float = 60.0,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        # Probe with tp_app rather than pg_isready alone so initdb scripts (01-roles.sql)
        # have definitely finished and Postgres has completed its post-init restart.
        probe = _run_docker(
            docker_bin,
            [
                "exec",
                "-e",
                "PGPASSWORD=tp_app_local_dev",
                container,
                "psql",
                "-h",
                "127.0.0.1",
                "-U",
                "tp_app",
                "-d",
                "travel_partner",
                "-tAc",
                "SELECT PostGIS_Version()",
            ],
            check=False,
        )
        if probe.returncode == 0 and probe.stdout.strip():
            worker_probe = _run_docker(
                docker_bin,
                [
                    "exec",
                    "-e",
                    "PGPASSWORD=tp_worker_local_dev",
                    container,
                    "psql",
                    "-h",
                    "127.0.0.1",
                    "-U",
                    "tp_worker",
                    "-d",
                    "travel_partner",
                    "-tAc",
                    "SELECT current_user",
                ],
                check=False,
            )
            if worker_probe.returncode == 0 and worker_probe.stdout.strip() == "tp_worker":
                return
        time.sleep(1.0)
    logs = _run_docker(docker_bin, ["logs", container], check=False)
    raise RuntimeError(
        f"PostgreSQL container failed to initialize roles/PostGIS:\n{logs.stdout}\n{logs.stderr}"
    )


def _wait_for_loki_ready(
    docker_bin: str,
    container: str,
    loki_port: int,
    *,
    timeout_seconds: float = 45.0,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            status, _, body = _http_get(f"http://127.0.0.1:{loki_port}/ready")
            if status == 200 and "ready" in body.decode("utf-8", errors="replace").lower():
                return
        except urllib.error.URLError, TimeoutError, OSError:
            pass
        time.sleep(1.0)
    logs = _run_docker(docker_bin, ["logs", container], check=False)
    raise RuntimeError(f"Loki did not become ready:\n{logs.stdout}\n{logs.stderr}")


def _wait_for_container_healthy(
    docker_bin: str,
    container: str,
    *,
    timeout_seconds: float = 45.0,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    last_status = "unknown"
    while time.monotonic() < deadline:
        inspect = _run_docker(
            docker_bin,
            ["inspect", "--format", "{{.State.Health.Status}}", container],
            check=False,
        )
        if inspect.returncode == 0:
            last_status = inspect.stdout.strip()
            if last_status == "healthy":
                return
        time.sleep(1.0)
    logs = _run_docker(docker_bin, ["logs", container], check=False)
    raise RuntimeError(
        f"Container {container} did not reach healthy state (last={last_status}):\n"
        f"{logs.stdout}\n{logs.stderr}"
    )


def _extract_metric_value(metrics_text: str, metric_name: str, label_fragment: str) -> float | None:
    pattern = re.compile(
        rf"^{re.escape(metric_name)}\{{[^}}]*{re.escape(label_fragment)}[^}}]*\}}\s+([0-9eE.+-]+)$",
        re.MULTILINE,
    )
    match = pattern.search(metrics_text)
    if match is None:
        return None
    return float(match.group(1))


def _verify_json_logs_without_secrets(
    logs_output: str,
    *,
    required_events: set[str],
    label: str,
) -> None:
    for secret in _FORBIDDEN_LOG_SECRETS:
        if secret in logs_output:
            raise RuntimeError(f"Secret value leaked in {label} container logs.")

    observed_events: set[str] = set()
    for raw_line in logs_output.splitlines():
        stripped = raw_line.strip()
        if not stripped or not stripped.startswith("{"):
            continue
        parsed = json.loads(stripped)
        event = parsed.get("event")
        if isinstance(event, str):
            observed_events.add(event)

    missing = required_events - observed_events
    if missing:
        raise RuntimeError(
            f"Missing structured log events {sorted(missing)} in {label} logs:\n{logs_output}"
        )


def _wait_for_loki_events(
    docker_bin: str,
    *,
    loki_port: int,
    alloy_container: str,
    service_name: str,
    required_events: set[str],
    timeout_seconds: float = 35.0,
) -> None:
    deadline = time.monotonic() + timeout_seconds
    observed_events: set[str] = set()
    query = f'{{service="{service_name}", environment="local"}}'

    while time.monotonic() < deadline:
        now_ns = time.time_ns()
        params = urllib.parse.urlencode(
            {
                "query": query,
                "start": str(now_ns - 300_000_000_000),
                "end": str(now_ns + 60_000_000_000),
                "limit": "100",
            }
        )
        try:
            status, _, body = _http_get(
                f"http://127.0.0.1:{loki_port}/loki/api/v1/query_range?{params}"
            )
            if status == 200:
                payload = json.loads(body.decode("utf-8"))
                streams = payload.get("data", {}).get("result", [])
                for stream in streams:
                    for _, line in stream.get("values", []):
                        for secret in _FORBIDDEN_LOG_SECRETS:
                            if secret in line:
                                raise RuntimeError(
                                    f"Secret leaked into Loki log stream for {service_name}."
                                )
                        if isinstance(line, str) and line.strip().startswith("{"):
                            parsed_line = json.loads(line)
                            event = parsed_line.get("event")
                            if isinstance(event, str):
                                observed_events.add(event)
                if required_events <= observed_events:
                    return
        except urllib.error.URLError, TimeoutError, OSError:
            pass
        time.sleep(1.0)

    alloy_logs = _run_docker(docker_bin, ["logs", alloy_container], check=False)
    raise RuntimeError(
        f"Loki did not ingest required events {sorted(required_events)} for {service_name} "
        f"(observed={sorted(observed_events)}).\nAlloy logs:\n"
        f"{alloy_logs.stdout}\n{alloy_logs.stderr}"
    )


def verify_container_stack(
    *,
    image: str,
    skip_build: bool,
    no_cache: bool,
    keep_image: bool,
) -> None:
    docker_bin = _docker_bin()
    suffix = uuid4().hex[:8]
    network_name = f"tp-smoke-net-{suffix}"
    pgdata_volume = f"tp-smoke-pgdata-{suffix}"
    logs_volume = f"tp-smoke-logs-{suffix}"
    postgres_name = f"tp-smoke-pg-{suffix}"
    loki_name = f"tp-smoke-loki-{suffix}"
    alloy_name = f"tp-smoke-alloy-{suffix}"
    api_name = f"tp-smoke-api-{suffix}"
    worker_name = f"tp-smoke-worker-{suffix}"
    built_image = False

    if not skip_build:
        build_args = ["build"]
        if no_cache:
            build_args.append("--no-cache")
        build_args.extend(["-t", image, str(BACKEND_DIR)])
        print(f"[1/7] Building container image {image}...")
        _run_docker(docker_bin, build_args, capture_output=False)
        built_image = True
    else:
        print(f"[1/7] Reusing pre-built container image {image}...")

    try:
        print(
            "[2/7] Verifying non-root user, CPython 3.14 GIL, image hygiene, and local storage..."
        )
        hygiene = _run_docker(
            docker_bin,
            [
                "run",
                "--rm",
                *_HARDENED_RUN_FLAGS,
                "--tmpfs",
                "/var/lib/travel-partner/objects:uid=10001,gid=10001",
                image,
                "python",
                "-c",
                _IMAGE_HYGIENE_PROBE,
            ],
        )
        print(f"      {hygiene.stdout.strip()}")

        print("[3/7] Starting isolated PostgreSQL 17 / PostGIS 3.5, Loki, and Alloy...")
        _run_docker(docker_bin, ["network", "create", network_name])
        _run_docker(docker_bin, ["volume", "create", pgdata_volume])
        _run_docker(docker_bin, ["volume", "create", logs_volume])

        _run_docker(
            docker_bin,
            [
                "run",
                "-d",
                "--name",
                postgres_name,
                "--network",
                network_name,
                "--network-alias",
                "postgres",
                "-e",
                "POSTGRES_DB=travel_partner",
                "-e",
                "POSTGRES_USER=postgres",
                "-e",
                f"POSTGRES_PASSWORD={_POSTGRES_SUPERUSER_PASSWORD}",
                "-v",
                f"{pgdata_volume}:/var/lib/postgresql/data",
                "-v",
                f"{POSTGRES_INIT_DIR.resolve()}:/docker-entrypoint-initdb.d:ro",
                POSTGRES_IMAGE,
            ],
        )
        _run_docker(
            docker_bin,
            [
                "run",
                "-d",
                "--name",
                loki_name,
                "--network",
                network_name,
                "--network-alias",
                "loki",
                "-p",
                "127.0.0.1:0:3100",
                "-v",
                f"{LOKI_CONFIG_PATH.resolve()}:/etc/loki/loki-config.yml:ro",
                LOKI_IMAGE,
                "-config.file=/etc/loki/loki-config.yml",
            ],
        )
        # Start Alloy before API/worker to prove a read-only mount never breaks non-root copy-up.
        _run_docker(
            docker_bin,
            [
                "run",
                "-d",
                "--name",
                alloy_name,
                "--network",
                network_name,
                "-v",
                f"{ALLOY_CONFIG_PATH.resolve()}:/etc/alloy/config.alloy:ro",
                "-v",
                f"{logs_volume}:/var/log/travel-partner-container:ro",
                ALLOY_IMAGE,
                "run",
                "--server.http.listen-addr=0.0.0.0:12345",
                "--storage.path=/var/lib/alloy/data",
                "/etc/alloy/config.alloy",
            ],
        )

        _wait_for_postgres_roles(docker_bin, postgres_name)
        loki_port = _published_loopback_port(docker_bin, loki_name, "3100/tcp")
        _wait_for_loki_ready(docker_bin, loki_name, loki_port)

        print("[4/7] Verifying role isolation and running containerized Alembic migrations...")
        # Least-privilege runtime role tp_app must be rejected if passed as migrator URL.
        rejected_migrate = _run_docker(
            docker_bin,
            [
                "run",
                "--rm",
                "--network",
                network_name,
                *_HARDENED_RUN_FLAGS,
                "-e",
                "TP_ENVIRONMENT=local",
                "-e",
                f"TP_DB_MIGRATOR_URL={_APP_DSN}",
                image,
                "alembic",
                "upgrade",
                "head",
            ],
            check=False,
        )
        _require(
            rejected_migrate.returncode != 0,
            "Runtime role tp_app unexpectedly succeeded running DDL migrations.",
        )

        # Isolated tp_migrator applies migrations cleanly and idempotently.
        for run_index in (1, 2):
            _run_docker(
                docker_bin,
                [
                    "run",
                    "--rm",
                    "--network",
                    network_name,
                    *_HARDENED_RUN_FLAGS,
                    "-e",
                    "TP_ENVIRONMENT=local",
                    "-e",
                    f"TP_DB_MIGRATOR_URL={_MIGRATOR_DSN}",
                    image,
                    "alembic",
                    "upgrade",
                    "head",
                ],
            )
            print(f"      Alembic upgrade head pass {run_index}/2 OK")

        print("[5/7] Starting hardened containerized API and probing live/ready/metrics/auth...")
        _run_docker(
            docker_bin,
            [
                "run",
                "-d",
                "--name",
                api_name,
                "--network",
                network_name,
                *_HARDENED_RUN_FLAGS,
                "--tmpfs",
                "/var/lib/travel-partner/objects:uid=10001,gid=10001",
                "-v",
                f"{logs_volume}:/var/log/travel-partner",
                "--health-interval=2s",
                "--health-start-period=2s",
                "-p",
                "127.0.0.1:0:8000",
                "-e",
                "TP_ENVIRONMENT=local",
                "-e",
                "TP_TRUSTED_HOSTS=localhost,127.0.0.1,host.docker.internal,api",
                "-e",
                "TP_DATABASE_ENABLED=true",
                "-e",
                f"TP_DATABASE_URL={_APP_DSN}",
                "-e",
                "TP_METRICS_ENABLED=true",
                "-e",
                "TP_LOG_FILE_PATH=/var/log/travel-partner/api.jsonl",
                "-e",
                "TP_STORAGE_PROVIDER=local",
                image,
                "travel-partner-api",
            ],
        )
        _wait_for_container_healthy(docker_bin, api_name)
        api_port = _published_loopback_port(docker_bin, api_name, "8000/tcp")
        base_url = f"http://127.0.0.1:{api_port}"

        live_status, live_headers, live_body = _http_get(f"{base_url}/health/live")
        _require(live_status == 200, f"Unexpected /health/live status {live_status}: {live_body!r}")
        _require(json.loads(live_body) == {"status": "alive"}, f"Bad /health/live: {live_body!r}")
        _require("x-request-id" in live_headers, "Missing X-Request-ID header on /health/live")

        ready_status, _, ready_body = _http_get(f"{base_url}/health/ready")
        _require(
            ready_status == 200, f"Unexpected /health/ready status {ready_status}: {ready_body!r}"
        )
        _require(
            json.loads(ready_body) == {"status": "ready"}, f"Bad /health/ready: {ready_body!r}"
        )

        metrics_status, _, metrics_body = _http_get(f"{base_url}/metrics")
        _require(metrics_status == 200, f"Unexpected /metrics status {metrics_status}")
        _require(
            "http_requests_total" in metrics_body.decode("utf-8"),
            "Expected http_requests_total in API /metrics response",
        )

        me_status, me_headers, me_body = _http_get(f"{base_url}/api/v1/me")
        _require(me_status == 503, f"Expected 503 on /api/v1/me, got {me_status}: {me_body!r}")
        _require(
            "application/problem+json" in me_headers.get("content-type", ""),
            f"Expected problem+json media type, got {me_headers.get('content-type')!r}",
        )
        _require(
            json.loads(me_body)["code"] == "AUTH_NOT_CONFIGURED",
            f"Unexpected /api/v1/me error body: {me_body!r}",
        )

        api_logs = _run_docker(docker_bin, ["logs", api_name])
        _verify_json_logs_without_secrets(
            f"{api_logs.stdout}\n{api_logs.stderr}",
            required_events={"app.started", "http.request_completed"},
            label="api",
        )
        print(f"      API healthy and verified on 127.0.0.1:{api_port}")

        print("[6/7] Starting hardened containerized worker and verifying polls + graceful stop...")
        _run_docker(
            docker_bin,
            [
                "run",
                "-d",
                "--name",
                worker_name,
                "--network",
                network_name,
                *_HARDENED_RUN_FLAGS,
                "--tmpfs",
                "/var/lib/travel-partner/objects:uid=10001,gid=10001",
                "-v",
                f"{logs_volume}:/var/log/travel-partner",
                "--no-healthcheck",
                "-p",
                "127.0.0.1:0:9101",
                "-e",
                "TP_ENVIRONMENT=local",
                "-e",
                "TP_DATABASE_ENABLED=true",
                "-e",
                f"TP_DATABASE_URL={_WORKER_DSN}",
                "-e",
                "TP_METRICS_ENABLED=true",
                "-e",
                "TP_LOG_FILE_PATH=/var/log/travel-partner/worker.jsonl",
                "-e",
                "TP_WORKER_POLL_SECONDS=0.5",
                "-e",
                "TP_WORKER_METRICS_HOST=0.0.0.0",
                "-e",
                "TP_WORKER_METRICS_PORT=9101",
                "-e",
                "TP_STORAGE_PROVIDER=local",
                image,
                "travel-partner-worker",
            ],
        )
        worker_port = _published_loopback_port(docker_bin, worker_name, "9101/tcp")
        deadline = time.monotonic() + 30.0
        dispatcher_ts: float | None = None
        runner_ts: float | None = None
        scheduler_ts: float | None = None
        while time.monotonic() < deadline:
            try:
                live_status, _, live_body = _http_get(f"http://127.0.0.1:{worker_port}/health/live")
                status, _, body = _http_get(f"http://127.0.0.1:{worker_port}/metrics")
                if live_status == 200 and status == 200:
                    live_json = json.loads(live_body.decode("utf-8"))
                    _require(
                        live_json == {"status": "alive"},
                        f"Unexpected worker /health/live payload: {live_json!r}",
                    )
                    text = body.decode("utf-8")
                    dispatcher_ts = _extract_metric_value(
                        text,
                        "queue_last_successful_poll_timestamp_seconds",
                        'stage="dispatcher"',
                    )
                    runner_ts = _extract_metric_value(
                        text,
                        "queue_last_successful_poll_timestamp_seconds",
                        'stage="runner"',
                    )
                    scheduler_ts = _extract_metric_value(
                        text,
                        "queue_last_successful_poll_timestamp_seconds",
                        'stage="scheduler"',
                    )
                    if (
                        dispatcher_ts is not None
                        and dispatcher_ts > 0
                        and runner_ts is not None
                        and runner_ts > 0
                        and scheduler_ts is not None
                        and scheduler_ts > 0
                        and "trip_lifecycle_overdue_count" in text
                    ):
                        break
            except urllib.error.URLError, TimeoutError, OSError:
                pass
            time.sleep(0.5)
        else:
            worker_logs = _run_docker(docker_bin, ["logs", worker_name], check=False)
            raise RuntimeError(
                f"Worker did not report fresh poll metrics (dispatcher={dispatcher_ts}, "
                f"runner={runner_ts}, scheduler={scheduler_ts}):\n"
                f"{worker_logs.stdout}\n{worker_logs.stderr}"
            )

        _run_docker(docker_bin, ["stop", "-t", "10", worker_name])
        exit_code_raw = _run_docker(
            docker_bin,
            ["inspect", "--format", "{{.State.ExitCode}}", worker_name],
        ).stdout.strip()
        _require(
            exit_code_raw == "0",
            f"Worker exited non-zero on SIGTERM: {exit_code_raw}",
        )

        worker_logs = _run_docker(docker_bin, ["logs", worker_name])
        _verify_json_logs_without_secrets(
            f"{worker_logs.stdout}\n{worker_logs.stderr}",
            required_events={"worker.started", "worker.stopped"},
            label="worker",
        )
        print(f"      Worker polled DB cleanly on 127.0.0.1:{worker_port} and stopped with exit 0")

        print("[7/7] Verifying containerized API and worker JSONL logs reach Loki via Alloy...")
        _wait_for_loki_events(
            docker_bin,
            loki_port=loki_port,
            alloy_container=alloy_name,
            service_name="travel-partner-api",
            required_events={"app.started", "http.request_completed"},
        )
        _wait_for_loki_events(
            docker_bin,
            loki_port=loki_port,
            alloy_container=alloy_name,
            service_name="travel-partner-worker",
            required_events={"worker.started", "worker.stopped"},
        )
        print(f"      Loki ingested containerized API and worker logs on 127.0.0.1:{loki_port}")
        print("CONTAINER_STACK_VERIFIED_OK")
    finally:
        # Remove containers with -v so any image-declared anonymous volumes are removed too.
        for container in (alloy_name, loki_name, worker_name, api_name, postgres_name):
            _run_docker(docker_bin, ["rm", "-f", "-v", container], check=False)
        for volume in (logs_volume, pgdata_volume):
            _run_docker(docker_bin, ["volume", "rm", "-f", volume], check=False)
        _run_docker(docker_bin, ["network", "rm", network_name], check=False)
        if built_image and not keep_image:
            _run_docker(docker_bin, ["rmi", image], check=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build and run clean end-to-end verification of the backend container stack."
    )
    parser.add_argument(
        "--image",
        default="travel-partner-backend:smoke",
        help="Docker image tag to build or verify.",
    )
    parser.add_argument(
        "--skip-build",
        action="store_true",
        help="Skip docker build and verify an already-built image tag.",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="Pass --no-cache to docker build for clean-build verification.",
    )
    parser.add_argument(
        "--keep-image",
        action="store_true",
        help="Keep the built smoke image after verification completes.",
    )
    args = parser.parse_args(argv)
    verify_container_stack(
        image=args.image,
        skip_build=args.skip_build,
        no_cache=args.no_cache,
        keep_image=args.keep_image,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
