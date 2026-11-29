# Monitoring and Alerts Runbook (`FND-11`, `FND-14`)

This runbook documents the TravelPartner observability topology, local resource guidance, investigation queries, maintenance silencing, and alert response procedures for all Grafana alert rules in `infra/observability/grafana/provisioning/alerting/alerts.yml`.

## 1. Single-Pipeline Topology

Each telemetry signal has exactly one collection path:

| Component | Port (Loopback) | Sole Responsibility | Explicitly Excluded |
| --- | --- | --- | --- |
| FastAPI API (`travel-partner-api`) | `127.0.0.1:8000` | Allowlisted JSON logs (`stdout` + optional rotated JSONL file) and internal `GET /metrics` (hidden from public OpenAPI) | No raw PII, tokens, SQL bind values, or high-cardinality metric labels |
| Python Worker (`travel-partner-worker`) | `127.0.0.1:9101` | Allowlisted JSON logs + private loopback `/metrics` server serving cached DB queue snapshots | Never runs heavy SQL queries on scrape; leaves snapshots stale on poll failure |
| Prometheus (`prom/prometheus:v3.2.1`) | `127.0.0.1:9090` | **Sole metrics scraper and TSDB** (7-day or 2 GB retention) | No duplicate Grafana/Alloy alerting or remote-write |
| Grafana Alloy (`grafana/alloy:v1.7.5`) | `127.0.0.1:12345` | **Logs-only file tailer** (`./.data/logs` + `tp_app_logs` read-only volume -> Loki) | No `prometheus.scrape`, no `prometheus.remote_write`, no host Docker socket mount |
| Loki (`grafana/loki:3.4.2`) | `127.0.0.1:3100` | Log storage and LogQL queries (TSDB schema `v13`, filesystem object store, Compactor `168h` retention) | Not a business audit ledger (`audit_events` in PostgreSQL is authoritative) |
| Grafana (`grafana/grafana:11.5.2`) | `127.0.0.1:3000` | Dashboards and **sole alert evaluator** (anonymous auth disabled, sign-up disabled) | No distributed tracing / Tempo backend in foundation |

## 2. Opt-In Resource Guidance and Environment Boundaries

- **Local profile sizing**: Core development (`docker compose up -d`) stays completely independent of observability. Enable `docker-compose.observability.yml` only when investigating telemetry or running verification. Initial local design budget is **~1.5–2 GB RAM and 1–2 CPU cores** under light test load (design hypothesis — benchmarked later in `LOAD-01`).
- **Active series budget**: Keep total active Prometheus time series below **10,000** for the pet-project baseline. Never attach `request_id`, `operation_id`, `job_id`, `user_id`, `trip_id`, `document_id`, object keys, or raw URLs as metric labels.
- **Staging/production requirements (not satisfied by local compose)**:
  - Terminate TLS at ingress and place `/metrics`, Prometheus, Loki, and Alloy on a private trusted network only.
  - Put an authenticated gateway in front of Loki (`auth_enabled: false` is loopback-local only).
  - Configure Grafana authentication, persistent external contact points, and non-default admin credentials via secret store.
  - Keep Prometheus TSDB on local persistent block storage (never NFS/EFS) with at least 25% disk headroom.

## 3. Investigation Queries

### 3.1. Prometheus (PromQL)

Check target health and active TSDB head series count (against the `< 10,000` active-series budget; prefer `prometheus_tsdb_head_series` over `scrape_samples_scraped` so target outages or series churn do not understate cardinality):

```promql
up{job=~"travel-partner-api|travel-partner-worker|prometheus|alloy|loki"}
```

```promql
prometheus_tsdb_head_series
```

Check product API request rate, 5xx ratio, and aggregated p95 latency (always aggregate buckets with `sum by (le)` before `histogram_quantile`, excluding `/health/*` and `/metrics`):

```promql
sum by (route, status_code) (rate(http_requests_total{route!~"/health/.*|/metrics"}[5m]))
```

```promql
histogram_quantile(
  0.95,
  sum by (le) (rate(http_request_duration_seconds_bucket{route!~"/health/.*|/metrics"}[10m]))
)
```

Check worker two-stage queue health (dispatcher vs runner) and stale poll ages:

```promql
time() - queue_last_successful_poll_timestamp_seconds
```

```promql
max by (event_type) (outbox_oldest_undispatched_age_seconds)
```

```promql
max by (job_type) (job_oldest_due_age_seconds)
```

### 3.2. Loki (LogQL)

Keep indexed stream labels limited to `{service, environment, level}`. Search correlation identifiers inside the parsed JSON body:

```logql
{service="travel-partner-api", level="ERROR"} | json | request_id="<request_id>"
```

```logql
{service=~"travel-partner-api|travel-partner-worker"} | json | operation_id="<operation_id>"
```

```logql
{service="travel-partner-worker"} | json | job_id="<job_id>"
```

## 4. Alert Response Runbooks

Each section below matches the `runbook_url` annotation configured in `infra/observability/grafana/provisioning/alerting/alerts.yml`.

### API Target Down

- **Alert UID**: `tp-api-target-down` (`severity: critical`, `for: 2m`, `noDataState: Alerting`)
- **Trigger**: `min(up{job="travel-partner-api"}) < 1`
- **Triage**:
  1. Probe `GET http://127.0.0.1:8000/health/live` and `GET http://127.0.0.1:8000/metrics` directly; do not assume PostgreSQL is down solely from Prometheus scrape loss.
  2. Check API container/process status (`docker compose --profile app ps` or host process stdout) and verify `TP_METRICS_ENABLED=true`.
  3. Confirm `TP_TRUSTED_HOSTS` allows the Prometheus scrape host (`host.docker.internal` locally, or private service hostname in deployed networks).
  4. Inspect startup logs for sanitized `SettingsValidationError` or port conflicts.
- **Recovery**: Restart the API process or fix `TP_TRUSTED_HOSTS` / private network routing; confirm `up{job="travel-partner-api"} == 1` in Prometheus.

### API 5xx Ratio High

- **Alert UID**: `tp-api-5xx-ratio-high` (`severity: warning`, `for: 5m`, `noDataState: OK`)
- **Trigger**: Product API 5xx error ratio `> 5%` over 5 minutes with at least 20 requests (excludes `/health/*` and `/metrics`).
- **Triage**:
  1. Break down failing routes and error codes via `sum by (component, error_code) (increase(application_errors_total[5m]))`.
  2. Query Loki for `{service="travel-partner-api", level="ERROR"} | json` and correlate by `request_id` and `error_code`.
  3. Check `GET /health/ready` and PostgreSQL pool metrics (`db_pool_connections`, `db_pool_timeouts_total`).
  4. Check external dependency outcomes via `provider_requests_total` (JWKS, Supabase Storage, S3).
- **Recovery**: Follow the matching procedure in [Failure Modes and Recovery Runbook](failure-recovery.md) (database pool saturation, JWKS outage, or storage provider error). Roll back recent release if regression started immediately after deployment.

### API p95 Latency High

- **Alert UID**: `tp-api-p95-latency-high` (`severity: warning`, `for: 10m`, `noDataState: OK`)
- **Trigger**: Aggregated product API p95 latency `> 1s` over 10 minutes with at least 20 requests.
- **Triage**:
  1. Identify slow routes using `histogram_quantile(0.95, sum by (le, route) (rate(http_request_duration_seconds_bucket{route!~"/health/.*|/metrics"}[10m])))`.
  2. Check `http_requests_in_progress`, `db_pool_connections`, and `db_pool_timeouts_total` for pool saturation or slow queries.
  3. Check `provider_request_duration_seconds` for slow outbound calls (JWKS refresh, Supabase, S3).
- **Recovery**: Mitigate slow queries, DB contention, or degraded outbound dependencies; keep outbound HTTP calls strictly outside database transactions.

### Worker Dispatcher Stale

- **Alert UID**: `tp-worker-dispatcher-stale` (`severity: critical`, `for: 2m`, `noDataState: Alerting`)
- **Trigger**: `queue_last_successful_poll_timestamp_seconds{stage="dispatcher"}` is stale by `> 120s`, OR `outbox_oldest_undispatched_age_seconds > 60s`.
- **Why separated**: Dispatcher health is evaluated independently from the job runner so an idle job queue never masks a stalled outbox dispatcher.
- **Triage**:
  1. Verify `travel-partner-worker` is running and `up{job="travel-partner-worker"} == 1` on `127.0.0.1:9101/metrics`.
  2. Query Loki `{service="travel-partner-worker"} | json | stage="dispatcher"` for DB timeouts, lock contention, or unhandled errors.
  3. Inspect pending `outbox_messages` age and PostgreSQL connectivity (see [Failure Modes and Recovery Runbook — Worker Stall](failure-recovery.md#4-worker-stall-crash-recovery-and-audited-dlq-replay)).
- **Recovery**: Restore worker DB connectivity or restart the stalled worker process; dispatcher polling is idempotent via `UNIQUE(dedup_key)` and resumes automatically.

### Worker Runner Stale

- **Alert UID**: `tp-worker-runner-stale` (`severity: critical`, `for: 2m`, `noDataState: Alerting`)
- **Trigger**: `queue_last_successful_poll_timestamp_seconds{stage="runner"}` is stale by `> 120s`, OR `job_oldest_due_age_seconds > 60s`.
- **Triage**:
  1. Confirm `travel-partner-worker` metrics endpoint (`127.0.0.1:9101/metrics`) is reachable and compare `worker_last_heartbeat_timestamp_seconds{stage="runner"}` vs `queue_last_successful_poll_timestamp_seconds{stage="runner"}`.
  2. Query Loki `{service="travel-partner-worker"} | json | stage="runner"` for slow handlers, repeated retries, or DB pool timeouts.
  3. Verify active `LEASED` jobs are not stuck past `lease_expires_at` (see [Failure Modes and Recovery Runbook — Worker Stall](failure-recovery.md#4-worker-stall-crash-recovery-and-audited-dlq-replay)).
- **Recovery**: Unblock slow/failing handlers or restart crashed worker replicas; expired leases automatically reclaim safely via `FOR UPDATE SKIP LOCKED` and lease-token fencing.

### Worker Dead-Letter New

- **Alert UID**: `tp-worker-dead-letter-new` (`severity: warning`, `for: 0m`, `noDataState: OK`)
- **Trigger**: `sum(increase(worker_jobs_total{outcome="dead_letter"}[15m])) > 0`.
- **Triage**:
  1. Inspect dead-lettered `job_records` metadata (`id`, `job_type`, `attempt_count`, `last_error_code`, sanitized `last_error_summary`) and correlate Loki logs by `job_id` / `operation_id`.
  2. Distinguish `UNKNOWN_HANDLER` (missing/misdeployed handler registration) from permanent payload errors or exhausted transient retries.
  3. Confirm handler idempotency before replaying.
- **Recovery**: Fix the root cause first, then execute an **authorized, audited manual replay** via `replay_dead_letter_job` (see [Failure Modes and Recovery Runbook — Audited DLQ Replay](failure-recovery.md#4-worker-stall-crash-recovery-and-audited-dlq-replay)). Never blindly reset `status='PENDING'` via ad-hoc SQL without an audit record.

### Telemetry Target Down

- **Alert UID**: `tp-telemetry-target-down` (`severity: warning`, `for: 2m`, `noDataState: Alerting`)
- **Trigger**: `min(up{job=~"alloy|loki|prometheus"}) < 1`.
- **Impact**: Observability coverage is degraded, but **API request serving and transactional PostgreSQL `audit_events` remain unaffected**.
- **Triage**:
  1. Check `docker compose -f docker-compose.yml -f docker-compose.observability.yml ps` and container logs for `prometheus`, `alloy`, and `loki`.
  2. Validate configs with `promtool check config` and `alloy fmt`.
  3. Check Alloy `loki_write_sent_entries_total` / dropped entries and Loki `/ready`.
- **Recovery**: Restart the unhealthy telemetry container. Alloy resumes from persisted file offsets in `tp_alloy_data`; note that crash/restart boundaries provide at-least-once / bounded-loss telemetry, never replacing PostgreSQL `audit_events`.

### Telemetry Disk Pressure

- **Thresholds**: Warning at **75%** volume/filesystem usage; critical at **85%** usage (per observability baseline; add host/volume alert exporter before production deploy).
- **Hard rule**: **Never delete domain PostgreSQL data or object storage files** to reclaim telemetry disk space.
- **Triage & Mitigation**:
  1. Check volume usage for `tp_prometheus_data` (7d / 2 GB target cap, plus WAL headroom) and `tp_loki_data` (Compactor `retention_period: 168h`, `retention_delete_delay: 2h`).
  2. Verify active series cardinality in Prometheus (`prometheus_tsdb_head_series < 10000`) and active streams in Loki (`max_streams_per_user: 500`) to catch accidental label explosion.
  3. Verify Loki Compactor is healthy (`compactor.retention_enabled: true`, `delete_request_store: filesystem`) and not blocked by permissions or disk-full errors.
  4. In local development, telemetry volumes can be safely reset without affecting domain data by stopping the observability overlay and removing only `tp_prometheus_data`, `tp_loki_data`, and `tp_alloy_data`.

## 5. Planned Maintenance and Alert Silencing

1. Before planned database migrations, container upgrades, or local stack teardown, create a scoped Grafana silence matching `component` (and `stage` if worker-only) with an explicit expiry and operator note.
2. Complete maintenance and verify `GET /health/ready` (`200`), `up == 1` across all 5 Prometheus jobs, and worker poll timestamps advancing.
3. Expire or delete the silence immediately after recovery so real incidents are never masked.

Related operational documents:

- [Operational Guide](../operations-guide.md)
- [Failure Modes and Recovery Runbook](failure-recovery.md)
- [Reliability Primitives Contracts](../reliability-contracts.md)
- [BASE-READY Evidence and Gate A Handoff](../base-ready-evidence.md)
