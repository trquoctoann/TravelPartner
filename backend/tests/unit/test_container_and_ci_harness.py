from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_ROOT = REPO_ROOT / "backend"


def test_dockerfile_is_multistage_digest_pinned_non_root_and_production_only() -> None:
    dockerfile = (BACKEND_ROOT / "Dockerfile").read_text(encoding="utf-8")
    python_version = (BACKEND_ROOT / ".python-version").read_text(encoding="utf-8").strip()

    assert f"python:{python_version}-slim-trixie@sha256:" in dockerfile
    assert "ghcr.io/astral-sh/uv:0.10.9@sha256:" in dockerfile
    assert "AS builder" in dockerfile
    assert "AS runtime" in dockerfile

    # Runtime dependencies must come strictly from uv.lock without dev tooling.
    assert "uv sync --locked --no-dev --no-install-project" in dockerfile
    assert "uv sync --locked --no-dev --no-editable" in dockerfile
    assert "uv sync --frozen" not in dockerfile

    # Explicit non-root UID/GID must be active in the runtime stage.
    user_lines = [
        line.strip() for line in dockerfile.splitlines() if line.strip().startswith("USER ")
    ]
    assert user_lines, "Dockerfile must define an explicit non-root USER"
    final_user = user_lines[-1].split(maxsplit=1)[1]
    assert final_user == "10001:10001"
    assert not final_user.startswith(("root", "0:"))

    assert "HEALTHCHECK " in dockerfile
    assert "/health/live" in dockerfile
    assert 'CMD ["travel-partner-api"]' in dockerfile

    # Never copy local docs, secrets, tests, or VCS directories into the image.
    copy_lines = [
        line.strip() for line in dockerfile.splitlines() if line.strip().startswith("COPY ")
    ]
    for copy_line in copy_lines:
        for forbidden in ("docs", ".local", ".env", ".git", "tests", "scripts"):
            assert forbidden not in copy_line, f"Forbidden COPY target in Dockerfile: {copy_line}"


def test_dockerignore_excludes_local_docs_secrets_caches_and_tests() -> None:
    root_ignore = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    backend_ignore = (BACKEND_ROOT / ".dockerignore").read_text(encoding="utf-8")

    for required in ("docs", ".local", ".env", ".git", ".data", ".venv"):
        assert required in root_ignore, f"Root .dockerignore must exclude {required}"
        assert required in backend_ignore, f"backend/.dockerignore must exclude {required}"

    # Backend build context must default-deny and only allow explicit build/runtime inputs.
    backend_lines = [
        line.strip()
        for line in backend_ignore.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert backend_lines[0] == "*"
    allowed = {line[1:] for line in backend_lines if line.startswith("!")}
    assert {
        "pyproject.toml",
        "uv.lock",
        ".python-version",
        "alembic.ini",
        "migrations",
        "src",
    } <= allowed
    assert not any(
        entry.startswith(("tests", "scripts", "docs", ".local", ".env")) for entry in allowed
    )


def test_docker_compose_preserves_postgres_default_and_hardens_app_profile() -> None:
    compose: dict[str, Any] = yaml.safe_load(
        (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    )
    services: dict[str, Any] = compose["services"]
    assert set(services.keys()) == {"postgres", "migrate", "api", "worker"}

    # Default `docker compose up -d` starts only PostgreSQL for lightweight host development.
    assert "profiles" not in services["postgres"]
    pg_hc = " ".join(str(part) for part in services["postgres"]["healthcheck"]["test"])
    assert "-h 127.0.0.1" in pg_hc, (
        "Postgres healthcheck must probe TCP 127.0.0.1 so initdb completes before migrate starts"
    )
    for name in ("migrate", "api", "worker"):
        assert services[name].get("profiles") == ["app"], (
            f"{name} must belong to opt-in app profile"
        )
        assert services[name]["build"]["context"] == "./backend"
        assert services[name]["read_only"] is True
        assert services[name]["cap_drop"] == ["ALL"]
        assert "no-new-privileges:true" in services[name]["security_opt"]
        for vol in services[name].get("volumes", []):
            assert "docker.sock" not in str(vol)

    # Every published host port must bind strictly to loopback 127.0.0.1.
    for name, svc in services.items():
        for port_entry in svc.get("ports", []):
            assert str(port_entry).startswith("127.0.0.1:"), (
                f"Service {name} port {port_entry!r} must bind to 127.0.0.1 only"
            )

    # Strict role separation: migrator uses tp_migrator, API uses tp_app, worker uses tp_worker.
    migrate_env = services["migrate"]["environment"]
    migrate_parsed = urlparse(str(migrate_env["TP_DB_MIGRATOR_URL"]))
    assert migrate_parsed.username == "tp_migrator"
    assert "TP_DATABASE_URL" not in migrate_env
    assert services["migrate"]["restart"] == "no"
    assert services["migrate"]["healthcheck"] == {"disable": True}

    expected_runtime_users = {"api": "tp_app", "worker": "tp_worker"}
    for runtime_name, expected_user in expected_runtime_users.items():
        env = services[runtime_name]["environment"]
        runtime_parsed = urlparse(str(env["TP_DATABASE_URL"]))
        assert runtime_parsed.username == expected_user
        assert "TP_DB_MIGRATOR_URL" not in env
        assert str(env["TP_LOG_FILE_PATH"]) == f"/var/log/travel-partner/{runtime_name}.jsonl"
        assert "tp_app_logs:/var/log/travel-partner" in services[runtime_name]["volumes"]
        depends = services[runtime_name]["depends_on"]
        assert depends["migrate"]["condition"] == "service_completed_successfully"
        assert depends["postgres"]["condition"] == "service_healthy"

    assert "tp_app_logs" in compose["volumes"]

    # Worker must override the API default /health/live port so it checks its own private server.
    worker_hc = services["worker"]["healthcheck"]
    assert "9101/health/live" in " ".join(str(part) for part in worker_hc["test"])

    # API trusted hosts must accept localhost, loopback, host.docker.internal, and internal service.
    api_trusted = {
        h.strip().lower()
        for h in str(services["api"]["environment"]["TP_TRUSTED_HOSTS"]).split(",")
        if h.strip()
    }
    assert {"localhost", "127.0.0.1", "host.docker.internal", "api"} <= api_trusted

    # Observability overlay must mount the shared container log volume read-only into Alloy.
    obs_compose: dict[str, Any] = yaml.safe_load(
        (REPO_ROOT / "docker-compose.observability.yml").read_text(encoding="utf-8")
    )
    alloy_volumes = [str(v) for v in obs_compose["services"]["alloy"]["volumes"]]
    assert "tp_app_logs:/var/log/travel-partner-container:ro" in alloy_volumes
    assert "tp_app_logs" in obs_compose["volumes"]
    alloy_cfg = (REPO_ROOT / "infra" / "observability" / "alloy" / "config.alloy").read_text(
        encoding="utf-8"
    )
    assert "/var/log/travel-partner-container/*.jsonl" in alloy_cfg


def test_verify_container_stack_script_has_valid_cli_entrypoint() -> None:
    script_text = (BACKEND_ROOT / "scripts" / "verify_container_stack.py").read_text(
        encoding="utf-8"
    )
    assert "def verify_container_stack(" in script_text
    assert '["rm", "-f", "-v", container]' in script_text
    assert '["volume", "rm", "-f", volume]' in script_text
    assert 'service_name="travel-partner-api"' in script_text
    assert 'service_name="travel-partner-worker"' in script_text
    assert re.search(r"CONTAINER_STACK_VERIFIED_OK", script_text) is not None


def test_backend_ci_workflow_covers_types_container_smoke_and_security_scans() -> None:
    workflow_text = (REPO_ROOT / ".github" / "workflows" / "backend-ci.yml").read_text(
        encoding="utf-8"
    )
    workflow: dict[Any, Any] = yaml.safe_load(workflow_text)

    # PyYAML parses top-level `on:` as boolean True in YAML 1.1 mode.
    triggers: dict[str, Any] = workflow.get("on") or workflow[True]
    for event_name in ("push", "pull_request"):
        paths = set(triggers[event_name]["paths"])
        assert {
            "backend/**",
            "contracts/**",
            "infra/**",
            "docker-compose*.yml",
            ".dockerignore",
            ".github/**",
        } <= paths

    jobs: dict[str, Any] = workflow["jobs"]
    assert set(jobs.keys()) == {
        "backend-checks",
        "backend-db-integration",
        "backend-container-and-security",
    }

    assert "mypy --platform linux src tests scripts" in workflow_text
    assert "mypy --platform win32 src tests scripts" in workflow_text
    assert "scripts/export_openapi.py --check" in workflow_text
    assert "docker compose --profile app config --quiet" in workflow_text
    assert "scripts/verify_container_stack.py" in workflow_text
    assert "--no-cache" in workflow_text
    assert "aquasec/trivy:0.62.1@sha256:" in workflow_text
    assert "--scanners secret --severity HIGH,CRITICAL --exit-code 1" in workflow_text
    assert "docker.sock" not in workflow_text
