from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
import yaml

from travel_partner.bootstrap.config import SettingsValidationError, load_worker_settings
from travel_partner.core.auth import AuthorizationRequest, Principal
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.accounts.domain.policies import R1PolicyAuthorizer
from travel_partner.platform.metrics import WorkerMetrics, WorkerMetricsServer
from travel_partner.platform.worker_operator import (
    WORKER_OPERATOR_ACTIONS,
    WorkerOperatorPolicyAuthorizer,
    build_trusted_operator_principal,
    resolve_cli_operator_principal,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


async def test_operator_policy_fails_closed_for_unconfigured_rogue_and_app_principals() -> None:
    empty_policy = WorkerOperatorPolicyAuthorizer(allowed_operators=())
    allowed_policy = WorkerOperatorPolicyAuthorizer(allowed_operators=("ops.oncall",))
    app_policy = R1PolicyAuthorizer()

    trusted_op = build_trusted_operator_principal("ops.oncall")
    rogue_op = build_trusted_operator_principal("ops.rogue")
    customer_principal = Principal(
        issuer="https://auth.travelpartner.local",
        subject="user-1",
        internal_account_id=str(uuid4()),
        token_role="authenticated",
        scopes=frozenset(WORKER_OPERATOR_ACTIONS | {"trips:write", "sync:write"}),
    )

    for action in WORKER_OPERATOR_ACTIONS:
        req_empty = AuthorizationRequest(
            principal=trusted_op, action=action, resource_type="job", resource_id="*"
        )
        assert (await empty_policy.authorize(req_empty)).allowed is False

        req_ok = AuthorizationRequest(
            principal=trusted_op, action=action, resource_type="job", resource_id="*"
        )
        assert (await allowed_policy.authorize(req_ok)).allowed is True

        req_rogue = AuthorizationRequest(
            principal=rogue_op, action=action, resource_type="job", resource_id="*"
        )
        assert (await allowed_policy.authorize(req_rogue)).allowed is False

        req_customer = AuthorizationRequest(
            principal=customer_principal, action=action, resource_type="job", resource_id="*"
        )
        assert (await allowed_policy.authorize(req_customer)).allowed is False
        assert (await app_policy.authorize(req_customer)).allowed is False

    # Out-of-scope action is denied even for allowlisted operator.
    out_of_scope = AuthorizationRequest(
        principal=trusted_op, action="trip.delete", resource_type="trip", resource_id="1"
    )
    assert (await allowed_policy.authorize(out_of_scope)).allowed is False


def test_resolve_cli_operator_principal_rejects_unconfigured_and_fabricated_flags() -> None:
    with pytest.raises(AppError) as unconfigured_exc:
        resolve_cli_operator_principal(
            configured_operator_identity=None,
            requested_operator_id="ops.oncall",
        )
    assert unconfigured_exc.value.code == ErrorCode.FORBIDDEN

    with pytest.raises(AppError) as fabricated_exc:
        resolve_cli_operator_principal(
            configured_operator_identity="ops.oncall",
            requested_operator_id="ops.spoofed",
        )
    assert fabricated_exc.value.code == ErrorCode.FORBIDDEN

    principal = resolve_cli_operator_principal(
        configured_operator_identity="ops.oncall",
        requested_operator_id="ops.oncall",
    )
    assert principal.subject == "ops.oncall"
    assert principal.internal_account_id is None


def test_worker_settings_validates_operator_allowlist_and_redacts_summary() -> None:
    settings = load_worker_settings(
        env_file=None,
        worker_operator_allowlist="ops.oncall,ops.backup",
        worker_operator_identity="ops.oncall",
    )
    assert settings.worker_operator_allowlist == ("ops.oncall", "ops.backup")
    assert settings.worker_operator_identity == "ops.oncall"
    summary = settings.redacted_summary()
    assert summary["worker_operator_allowlist_count"] == 2
    assert summary["worker_operator_identity_configured"] is True
    assert "ops.oncall" not in str(summary)

    with pytest.raises(SettingsValidationError):
        load_worker_settings(env_file=None, worker_operator_allowlist="INVALID SPACE!")
    with pytest.raises(SettingsValidationError):
        load_worker_settings(env_file=None, worker_operator_identity="BAD IDENTITY")


async def test_worker_metrics_server_serves_health_live_and_bounds_cardinality() -> None:
    metrics = WorkerMetrics(max_dynamic_types=3)
    now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
    metrics.update_job_snapshot(
        rows=[
            ("type.a", 1, now - timedelta(seconds=10)),
            ("type.b", 2, now - timedelta(seconds=20)),
            ("type.c", 3, now - timedelta(seconds=30)),
            ("type.overflow", 4, now - timedelta(seconds=40)),
            ("bad label with spaces!", 5, now - timedelta(seconds=5)),
        ],
        now=now,
        future_rows=[("type.a", 10)],
        leased_rows=[("type.a", 1)],
        dead_letter_rows=[("type.a", 2)],
    )
    metrics.update_trip_lifecycle_snapshot(overdue_count=7, oldest_due_lag_seconds=125.5)

    server = WorkerMetricsServer(metrics=metrics, host="127.0.0.1", port=0)
    await server.start()
    try:
        assert server.bound_port is not None and server.bound_port > 0
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{server.bound_port}") as client:
            r_live = await client.get("/health/live")
            assert r_live.status_code == 200
            assert r_live.json() == {"status": "alive"}
            assert r_live.headers["cache-control"] == "no-store"

            r_head = await client.head("/health/live")
            assert r_head.status_code == 200
            assert r_head.content == b""

            r_post = await client.post("/health/live")
            assert r_post.status_code == 405
            assert r_post.headers["allow"] == "GET, HEAD"

            r_metrics = await client.get("/metrics")
            assert r_metrics.status_code == 200
            text = r_metrics.text
            assert 'job_dead_letter_count{job_type="type.a"} 2.0' in text
            assert 'job_leased_active{job_type="type.a"} 1.0' in text
            assert 'job_scheduled_future{job_type="type.a"} 10.0' in text
            assert "trip_lifecycle_overdue_count 7.0" in text
            assert "trip_lifecycle_transition_lag_seconds 125.5" in text
            assert 'job_type="other"' in text
            assert "type.overflow" not in text
            assert "bad label" not in text
    finally:
        await server.close()


def test_b0_worker_alert_rules_cover_target_down_scheduler_dlq_and_lifecycle_overdue() -> None:
    alerts_path = (
        REPO_ROOT
        / "infra"
        / "observability"
        / "grafana"
        / "provisioning"
        / "alerting"
        / "alerts.yml"
    )
    cfg: dict[str, Any] = yaml.safe_load(alerts_path.read_text(encoding="utf-8"))
    rules_by_uid = {str(rule["uid"]): rule for group in cfg["groups"] for rule in group["rules"]}

    target_down = rules_by_uid["tp-worker-target-down"]
    assert target_down["noDataState"] == "Alerting"
    assert 'up{job="travel-partner-worker"}' in target_down["data"][0]["model"]["expr"]

    sched_stale = rules_by_uid["tp-worker-scheduler-stale"]
    assert sched_stale["noDataState"] == "Alerting"
    assert 'stage="scheduler"' in sched_stale["data"][0]["model"]["expr"]
    assert "> bool 120" in sched_stale["data"][0]["model"]["expr"]

    dlq_persist = rules_by_uid["tp-worker-dead-letter-persistent"]
    assert "job_dead_letter_count" in dlq_persist["data"][0]["model"]["expr"]

    lc_overdue = rules_by_uid["tp-worker-lifecycle-overdue"]
    assert "trip_lifecycle_overdue_count" in lc_overdue["data"][0]["model"]["expr"]
    assert "R1.2-B3" in lc_overdue["annotations"]["description"]
