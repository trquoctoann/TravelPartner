from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from travel_partner.bootstrap.config import LOCAL_DEFAULT_TRUSTED_HOSTS
from travel_partner.platform.metrics import ApiMetrics, WorkerMetrics

REPO_ROOT = Path(__file__).resolve().parents[3]
OBS_DIR = REPO_ROOT / "infra" / "observability"
RUNBOOK_BASE_URL = "https://github.com/trquoctoann/TravelPartner/blob/main/"

_METRIC_NAME_RE = re.compile(
    r"\b(http_[a-z0-9_]+|application_[a-z0-9_]+|db_pool_[a-z0-9_]+|"
    r"provider_[a-z0-9_]+|outbox_[a-z0-9_]+|job_pending|job_oldest_[a-z0-9_]+|"
    r"job_dead_letter_count|job_leased_active|job_scheduled_future|"
    r"trip_lifecycle_[a-z0-9_]+|worker_[a-z0-9_]+|queue_[a-z0-9_]+)\b"
)


def _registered_metric_sample_names() -> set[str]:
    names: set[str] = set()
    for registry in (ApiMetrics().registry, WorkerMetrics().registry):
        for family in registry.collect():
            names.add(family.name)
            if family.type == "counter":
                names.add(f"{family.name}_total")
                names.add(f"{family.name}_created")
            elif family.type == "histogram":
                names.add(f"{family.name}_bucket")
                names.add(f"{family.name}_count")
                names.add(f"{family.name}_sum")
                names.add(f"{family.name}_created")
    return names


def test_observability_compose_uses_loopback_ports_pinned_images_and_no_docker_socket() -> None:
    compose_path = REPO_ROOT / "docker-compose.observability.yml"
    compose: dict[str, Any] = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    services: dict[str, Any] = compose["services"]
    assert set(services.keys()) == {"prometheus", "loki", "alloy", "grafana"}

    for name, svc in services.items():
        image = str(svc["image"])
        assert ":" in image and not image.endswith(":latest"), (
            f"{name} image must be version-pinned"
        )
        for port_entry in svc.get("ports", []):
            assert str(port_entry).startswith("127.0.0.1:"), (
                f"{name} port {port_entry!r} must bind to loopback 127.0.0.1 only"
            )
        for vol in svc.get("volumes", []):
            assert "docker.sock" not in str(vol), (
                f"{name} must not mount host Docker socket by default"
            )

    prom_cmd = " ".join(services["prometheus"]["command"])
    assert "--storage.tsdb.retention.time=7d" in prom_cmd
    assert "--storage.tsdb.retention.size=2GB" in prom_cmd

    grafana_env = services["grafana"]["environment"]
    assert str(grafana_env["GF_AUTH_ANONYMOUS_ENABLED"]).lower() == "false"
    assert str(grafana_env["GF_USERS_ALLOW_SIGN_UP"]).lower() == "false"


def test_prometheus_is_sole_metrics_scraper_and_alloy_is_logs_only() -> None:
    prom_cfg: dict[str, Any] = yaml.safe_load(
        (OBS_DIR / "prometheus" / "prometheus.yml").read_text(encoding="utf-8")
    )
    job_names = {job["job_name"] for job in prom_cfg["scrape_configs"]}
    assert job_names == {
        "prometheus",
        "travel-partner-api",
        "travel-partner-worker",
        "alloy",
        "loki",
    }
    api_job = next(j for j in prom_cfg["scrape_configs"] if j["job_name"] == "travel-partner-api")
    for target in api_job["static_configs"][0]["targets"]:
        host = str(target).split(":", 1)[0].lower()
        assert host in {h.lower() for h in LOCAL_DEFAULT_TRUSTED_HOSTS}, (
            f"Prometheus API target host {host!r} must be accepted by local trusted_hosts"
        )

    alloy_text = (OBS_DIR / "alloy" / "config.alloy").read_text(encoding="utf-8")
    alloy_code = "\n".join(
        line.split("//", 1)[0] for line in alloy_text.splitlines() if line.split("//", 1)[0].strip()
    )
    assert "loki.source.file" in alloy_code
    assert "loki.process" in alloy_code
    assert "loki.write" in alloy_code
    # Enforce single scrape pipeline: Alloy must NEVER scrape or remote-write metrics.
    assert "prometheus.scrape" not in alloy_code
    assert "prometheus.remote_write" not in alloy_code
    assert "discovery.docker" not in alloy_code

    # Only finite low-cardinality labels promoted in Alloy stage.labels.
    labels_match = re.search(r"stage\.labels\s*\{(.*?)\}", alloy_code, flags=re.DOTALL)
    assert labels_match is not None
    labels_block = labels_match.group(1)
    for forbidden_label in ("request_id", "operation_id", "job_id", "user_id", "trip_id"):
        assert forbidden_label not in labels_block


def test_loki_uses_tsdb_v13_and_compactor_7d_retention() -> None:
    loki_cfg: dict[str, Any] = yaml.safe_load(
        (OBS_DIR / "loki" / "loki-config.yml").read_text(encoding="utf-8")
    )
    schema = loki_cfg["schema_config"]["configs"][0]
    assert schema["store"] == "tsdb"
    assert schema["schema"] == "v13"
    assert schema["object_store"] == "filesystem"

    compactor = loki_cfg["compactor"]
    assert compactor["retention_enabled"] is True
    assert compactor["delete_request_store"] == "filesystem"

    limits = loki_cfg["limits_config"]
    assert limits["retention_period"] == "168h"
    assert limits["reject_old_samples"] is True


def test_grafana_provisioning_dashboards_and_alerts_match_registered_metrics() -> None:
    registered = _registered_metric_sample_names()

    datasources_cfg: dict[str, Any] = yaml.safe_load(
        (OBS_DIR / "grafana" / "provisioning" / "datasources" / "datasources.yml").read_text(
            encoding="utf-8"
        )
    )
    ds_uids = {ds["uid"] for ds in datasources_cfg["datasources"]}
    assert ds_uids == {"tp-prometheus", "tp-loki"}

    dashboards_cfg: dict[str, Any] = yaml.safe_load(
        (OBS_DIR / "grafana" / "provisioning" / "dashboards" / "dashboards.yml").read_text(
            encoding="utf-8"
        )
    )
    assert dashboards_cfg["providers"][0]["options"]["path"] == "/var/lib/grafana/dashboards"

    dashboard: dict[str, Any] = json.loads(
        (OBS_DIR / "grafana" / "dashboards" / "travel-partner-overview.json").read_text(
            encoding="utf-8"
        )
    )
    panel_titles = {panel["title"] for panel in dashboard["panels"]}
    assert "Stage 1: Outbox Pending & Oldest Undispatched Age" in panel_titles
    assert "Stage 2: Due Executable Jobs Pending & Oldest Due Age" in panel_titles

    prom_exprs: list[str] = []
    for panel in dashboard["panels"]:
        ds = panel.get("datasource", {})
        if isinstance(ds, dict) and ds.get("type") == "prometheus":
            for target in panel.get("targets", []):
                expr = str(target["expr"])
                prom_exprs.append(expr)
                if "histogram_quantile(" in expr:
                    assert "sum by (le" in expr, (
                        f"Histogram quantile must aggregate buckets before percentile: {expr}"
                    )

    # Product API overview queries must exclude /health/* and /metrics probes.
    assert any("/health/.*|/metrics" in expr for expr in prom_exprs)

    alerts_cfg: dict[str, Any] = yaml.safe_load(
        (OBS_DIR / "grafana" / "provisioning" / "alerting" / "alerts.yml").read_text(
            encoding="utf-8"
        )
    )
    alert_uids: set[str] = set()
    alert_exprs_by_uid: dict[str, str] = {}
    for group in alerts_cfg["groups"]:
        for rule in group["rules"]:
            uid = str(rule["uid"])
            alert_uids.add(uid)
            assert "for" in rule
            assert rule["noDataState"] in {"Alerting", "OK", "NoData"}
            assert rule["execErrState"] in {"Alerting", "Error", "OK"}
            annotations = rule.get("annotations", {})
            assert "runbook" not in annotations, (
                f"Alert rule {uid!r} must use Grafana's standard runbook_url annotation"
            )
            runbook_url = str(annotations.get("runbook_url", "")).strip()
            parsed_url = urlparse(runbook_url)
            assert parsed_url.scheme == "https" and parsed_url.netloc, (
                f"Alert rule {uid!r} runbook_url must be an accessible HTTPS URL: {runbook_url!r}"
            )
            assert runbook_url.startswith(RUNBOOK_BASE_URL) and parsed_url.fragment, (
                f"Alert rule {uid!r} runbook_url must target {RUNBOOK_BASE_URL}<path>#<anchor>"
            )
            rel_doc = runbook_url.removeprefix(RUNBOOK_BASE_URL).split("#", 1)[0]
            anchor = parsed_url.fragment
            doc_path = (REPO_ROOT / rel_doc).resolve()
            assert doc_path.is_file(), f"Alert {uid!r} runbook file missing: {rel_doc}"
            headings = {
                re.sub(
                    r"[^a-z0-9 -]",
                    "",
                    line.lstrip("#").strip().lower(),
                )
                .strip()
                .replace(" ", "-")
                for line in doc_path.read_text(encoding="utf-8").splitlines()
                if line.startswith("#")
            }
            assert anchor in headings, (
                f"Alert {uid!r} runbook_url anchor #{anchor} missing in {rel_doc}"
            )
            for item in rule["data"]:
                if item.get("datasourceUid") == "tp-prometheus":
                    expr = str(item["model"]["expr"])
                    prom_exprs.append(expr)
                    alert_exprs_by_uid[uid] = expr

    # Worker staleness alerts must emit explicit 0 when healthy (using `> bool`), never empty
    # vectors that would trigger false-positive No Data alerts under noDataState=Alerting.
    for worker_uid in ("tp-worker-dispatcher-stale", "tp-worker-runner-stale"):
        expr = alert_exprs_by_uid[worker_uid]
        assert "> bool 120" in expr
        assert "> bool 60" in expr
        assert "clamp_max(" in expr

    sched_expr = alert_exprs_by_uid["tp-worker-scheduler-stale"]
    assert 'stage="scheduler"' in sched_expr
    assert "> bool 120" in sched_expr
    assert "clamp_max(" in sched_expr

    assert {
        "tp-api-target-down",
        "tp-api-5xx-ratio-high",
        "tp-api-p95-latency-high",
        "tp-worker-target-down",
        "tp-worker-scheduler-stale",
        "tp-worker-dispatcher-stale",
        "tp-worker-runner-stale",
        "tp-worker-dead-letter-new",
        "tp-worker-dead-letter-persistent",
        "tp-worker-lifecycle-overdue",
        "tp-telemetry-target-down",
    }.issubset(alert_uids)

    # Every Prometheus metric referenced in dashboards or alerts must exist in our registries.
    referenced_metrics: set[str] = set()
    for expr in prom_exprs:
        referenced_metrics.update(_METRIC_NAME_RE.findall(expr))
    assert referenced_metrics, "Expected Prometheus expressions to reference application metrics"
    unknown = referenced_metrics - registered
    assert not unknown, f"Dashboards/alerts reference unregistered metrics: {sorted(unknown)}"
