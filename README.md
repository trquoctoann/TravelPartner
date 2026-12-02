# TravelPartner Foundation

Python/FastAPI modular monolith backend and Expo/React Native mobile shell for TravelPartner.

## Current Foundation Scope

This repository implements the complete technical foundation (**Batches A–D + `FND-12`–`FND-14` (`FND-01`–`FND-14`)**):
- `FND-01`: CPython 3.14 (standard GIL) package layout, locked `uv` dependencies, Ruff, strict `mypy`, `pytest`, layer-boundary checks, fast CI, and always-on local-path hygiene guard.
- `FND-02`: Typed `TP_` configuration registry (`AppSettings`, `WorkerSettings`, `MigratorSettings`), precedence (`override > process env > local-only .env > defaults`), fail-fast staging/production validation, sanitized startup errors and secret redaction, application factory, and process lifespan.
- `FND-03A` & `FND-03B` (`FND-03`): FastAPI HTTP shell, server-generated `X-Request-ID`, validated `X-Correlation-ID`, trusted-host/CORS/proxy-trust enforcement, allowlisted JSON access logging, RFC 9457 `application/problem+json` error mapping with strict validation redaction, `GET /health/live`, `GET /health/ready` wired to bounded PostgreSQL connectivity + build-packaged Alembic schema manifest checks (returning `503 READINESS_UNWIRED` when DB is disabled), and deterministic OpenAPI contract (`contracts/openapi.json`).
- `FND-04`: Pure `Principal`, `TokenVerifier`, `Authorizer`/`DenyByDefaultAuthorizer`, asymmetric RS256/ES256 `JwksTokenVerifier` with TTL cache and cooldown-bounded key rotation, fail-closed Bearer dependency (`503 AUTH_NOT_CONFIGURED` when auth is disabled), and `GET /api/v1/me`.
- `FND-05`: Local PostgreSQL 17 / PostGIS 3.5 stack with isolated `tp_migrator` and least-privilege `tp_app` roles (`NOSUPERUSER`, `NOBYPASSRLS`, no DDL), SQLAlchemy 2.1 async + `psycopg` 3 engine/session factory, cancellation-safe `SqlAlchemyUnitOfWork`, Alembic migrations isolated to `MigratorSettings`, and packaged `schema_manifest.json`.
- `FND-06`: Transactional idempotency ledger (`UNIQUE(actor_id, operation_id)` with server-derived actor keys, >=180-day retention), RFC 8785 (JCS) canonical command fingerprinting with strict float/duplicate-key/unknown-field rejection, fenced `IN_PROGRESS -> COMPLETED` UoW commits, retryable `409 IDEMPOTENCY_IN_PROGRESS` (`Retry-After`), `409 IDEMPOTENCY_MISMATCH`, and mandatory authorization re-checks before replay.
- `FND-07`: Transactional append-only `audit_events` writer (`AuditWriter`) committed inside the enclosing UoW with allowlisted, redacted metadata and PostgreSQL `tp_app` privilege enforcement (`SELECT, INSERT` only).
- `FND-08`: Transactional `outbox_messages`, separate `job_records` queue, idempotent `OutboxDispatcher`, PostgreSQL `FOR UPDATE SKIP LOCKED` leased `JobRunner` with lease-token fencing, exponential backoff with bounded jitter, unknown-handler quarantine to `DEAD_LETTER`, audited manual replay, and standalone worker process (`travel-partner-worker` / `python -m travel_partner.worker`). See `engineering/reliability-contracts.md`.
- `FND-09`: Provider-neutral `ObjectStorage` port, opaque locator/capability/error taxonomy, atomic create-only `LocalObjectStorage` (staging/partial-upload isolation, server-verified size & SHA-256, path/symlink/junction containment, injective physical keys), and `AuthorizedStorageService` with logical key deletion tombstones.
- `FND-10`: Private-bucket `SupabaseObjectStorage` (`x-upsert: false`, signed read URLs), `S3ObjectStorage` (bounded thread-pool `boto3` offload, `IfNoneMatch="*"`, `ChecksumSHA256`, SSE-S3/KMS, exact `VersionId` targeting, AWS SDK default credential chain only), config-driven factory with zero silent local fallback, and shared 3-adapter conformance suite. *(Verification status for cloud providers: **Local/contract verified; cloud provider live unverified** — no live cloud credentials or cloud provisioning in this phase.)*
- `FND-11`: Isolated per-app and per-worker `prometheus_client` registries, internal API `GET /metrics` (excluded from public OpenAPI), private loopback worker `/metrics` server (`TP_WORKER_METRICS_PORT`), bounded indexed DB queue snapshots with stale-on-error preservation, hardened JSON log/exception redaction, and opt-in local observability overlay (`docker-compose.observability.yml` + `infra/observability/` for Prometheus, logs-only Grafana Alloy, Loki TSDB v13 with 7-day Compactor retention, and Grafana datasources/dashboards/alerts with anonymous auth disabled).
- `FND-12`: Multi-stage digest-pinned non-root CPython 3.14 backend container image (`backend/Dockerfile` shared across API, worker, and Alembic migration CLI) with allowlist-first `.dockerignore`, opt-in hardened Compose `app` profile (`read_only`, `cap_drop: ALL`, `no-new-privileges`, loopback-only ports, strict `tp_migrator` vs `tp_app` role separation), end-to-end containerized verification script (`backend/scripts/verify_container_stack.py`), and expanded GitHub Actions backend CI harness (fast checks, cross-platform `mypy`, OpenAPI drift, import/secret boundary checks, PostgreSQL/PostGIS integration tests, clean container build/smoke, Compose/observability config validation, and pinned Trivy scans).
- `FND-13`: Expo SDK 52 / React Native / TypeScript mobile shell (`apps/mobile`) with Expo Router, React Native Paper + semantic tokens, English `i18next` resources (preserving Unicode user/place content verbatim), generated TypeScript OpenAPI types (`contracts/generated/openapi.d.ts` via `openapi-typescript` with drift verification), typed `openapi-fetch` API transport (`X-Correlation-ID`, Bearer injection via `expo-secure-store`, RFC 9457 Problem Details & transport error mapping, strict liveness-vs-readiness distinction), local `expo-sqlite` metadata lifecycle seam, shared cross-language money/time conformance fixtures (`contracts/conformance/money-v1.json`, `contracts/conformance/time-v1.json`), Jest/RNTL shell tests, and frozen-lockfile mobile CI (`.github/workflows/mobile-ci.yml`). *(Native Android emulator, iOS device builds, `OFFSEC-01` encrypted SQLite, and `SYNC-01` sync engine remain outside `FND-13` and unverified on physical devices.)*
- `FND-14`: Operational handoff documentation, runbooks, wired Grafana alert runbook links with automated CI drift checks, and `BASE-READY` gate evidence review.

**Gate Status:**
- `FND-01`–`FND-14`: implemented and accepted locally; **`BASE-READY`** accepted for local development baseline at `a384cc6` (all documented `NOT RUN` items and Trivy advisories retained in [`engineering/base-ready-evidence.md`](engineering/base-ready-evidence.md)).
- **Sprint 0 Gate A Discovery (in progress, max WIP 2):**
  - `AUTH-01` & `DATA-01`: accepted locally at `bdd1e3d` ([ADR-003](engineering/adr/003-postgres-rls-and-data-access.md), [evidence](engineering/spikes/auth-01-data-01-evidence.md)).
  - `SYNC-01`: verified locally — ready for owner sign-off ([ADR-004](engineering/adr/004-sync-protocol-and-offline-engine.md), [evidence](engineering/spikes/arch-01-sync-01-evidence.md)).
  - `ARCH-01`: host Walking Skeleton & Android JS bundle verified; **physical-device exit criterion remains `NOT RUN / BLOCKED ON DEVICE PREREQUISITES`** ([replan & unblock checklist](engineering/spikes/arch-01-sync-01-evidence.md#4-arch-01-physical-device-gap-and-actionable-unblock-replan)).
- **Not yet passed / pending:** `GATE-A-PASSED` and `R1.0 Walking Skeleton` / business feature slices.

## Operational Handoff, ADRs, and Runbooks

- [Operational Guide](engineering/operations-guide.md) — zero-AWS clean-clone setup, runtime profiles, role-isolated Alembic migrations, `Local`/`Supabase`/`S3` adapter switching, AWS exit procedure, mobile contract regeneration, and secret rotation.
- [Monitoring and Alerts Runbook](engineering/runbooks/monitoring-and-alerts.md) — single-pipeline observability topology, resource guidance, PromQL/LogQL queries, maintenance silencing, and alert response procedures linked from `infra/observability/grafana/provisioning/alerting/alerts.yml`.
- [Failure Modes and Recovery Runbook](engineering/runbooks/failure-recovery.md) — triage and recovery for migration/manifest mismatch, readiness/DB pool saturation, JWKS rotation/outage, worker crash recovery & audited DLQ replay, idempotency conflicts, storage exposure, and telemetry failures.
- [Reliability Primitives Contracts](engineering/reliability-contracts.md) — authoritative actor-key derivation, RFC 8785 fingerprinting, idempotency/audit/outbox/job state machines.
- [BASE-READY Evidence and Gate A Handoff](engineering/base-ready-evidence.md) — `FND-01`–`FND-14` commit traceability, actual wall-clock verification evidence, known gaps / `NOT RUN` register, and Sprint 0 Gate A handoff.
- [ADR-003: PostgreSQL/PostGIS Data Access and RLS](engineering/adr/003-postgres-rls-and-data-access.md) & [AUTH-01 / DATA-01 Evidence](engineering/spikes/auth-01-data-01-evidence.md) — Sprint 0 RLS under `tp_app`, transaction-local `DbActorContext` UoW seam, constraints/migrations/PostGIS proof, and queued `ARCH-01` prerequisites.
- [ADR-004: R1 Offline Sync Protocol and Engine](engineering/adr/004-sync-protocol-and-offline-engine.md) & [ARCH-01 / SYNC-01 Evidence](engineering/spikes/arch-01-sync-01-evidence.md) — Custom minimal sync vs PowerSync (`DEC-01`), R1 per-command offline capability matrix, real SQLite 3 + PostgreSQL 17 fault suite, host Walking Skeleton E2E, and physical-device unblock plan.

## Prerequisites

- [`uv`](https://docs.astral.sh/uv/)
- CPython 3.14 standard GIL (`backend/.python-version` pins `3.14.3`)
- Node.js (v21/v22) with Corepack / `pnpm@9.15.4` (for `apps/mobile` and TypeScript OpenAPI contract checks)
- Docker Desktop / Docker Compose (for local PostgreSQL 17 + PostGIS 3.5 integration tests and container builds)

## Local Commands

Start the local PostgreSQL/PostGIS database (bound to `127.0.0.1:5432`):

```powershell
docker compose up -d --wait
```

Apply Alembic migrations using the isolated migrator role (from `backend/`):

```powershell
cd backend
$env:TP_DB_MIGRATOR_URL = "postgresql+psycopg://tp_migrator:tp_migrator_local_dev@127.0.0.1:5432/travel_partner"
uv run --no-sync alembic upgrade head
```

Run fast verification checks (no database required):

```powershell
cd backend
uv sync --locked
uv run --no-sync ruff check src tests scripts migrations
uv run --no-sync ruff format --check src tests scripts migrations
uv run --no-sync mypy --platform linux src tests scripts
uv run --no-sync mypy --platform win32 src tests scripts
uv run --no-sync pytest -m "not integration"
uv run --no-sync python scripts/export_openapi.py --check
```

Run real PostgreSQL/PostGIS integration tests against the isolated `travel_partner_test` database (never targets the shared `travel_partner` dev database):

```powershell
cd backend
uv run --no-sync python scripts/bootstrap_test_db.py
uv run --no-sync pytest -m integration -v
```

Build the non-root multi-stage backend container image directly (build context must be `./backend`):

```powershell
docker build -t travel-partner-backend:local ./backend
```

Run the opt-in containerized application stack (`postgres`, one-shot `migrate` with `tp_migrator`, `api` on `127.0.0.1:8000` with `tp_app`, and `worker` with metrics on `127.0.0.1:9101` with `tp_app`):

```powershell
docker compose --profile app up --build -d
```

Run the isolated clean-build containerized verification harness (spawns an ephemeral PostGIS container on a temporary Docker network without touching the shared local development database):

```powershell
cd backend
uv run --no-sync python scripts/verify_container_stack.py --no-cache
```

To regenerate the OpenAPI snapshot after intentional HTTP contract changes:

```powershell
cd backend
uv run --no-sync python scripts/export_openapi.py
```

To run the API locally on the host (bind defaults to `127.0.0.1:8000`, access logging handled by structured JSON middleware; set `TP_LOG_FILE_PATH` when shipping rotated JSONL logs to the local Alloy/Loki profile):

```powershell
cd backend
$env:TP_LOG_FILE_PATH = "../.data/logs/api.jsonl"
uv run --no-sync travel-partner-api
```

To run the standalone background worker process locally on the host (requires `TP_DATABASE_ENABLED=true` and `TP_DATABASE_URL` configured for the runtime `tp_app` role; optionally set `TP_WORKER_METRICS_PORT=9101` and `TP_LOG_FILE_PATH` for the local observability profile):

```powershell
cd backend
$env:TP_DATABASE_ENABLED = "true"
$env:TP_DATABASE_URL = "postgresql+psycopg://tp_app:tp_app_local_dev@127.0.0.1:5432/travel_partner"
$env:TP_WORKER_METRICS_PORT = "9101"
$env:TP_LOG_FILE_PATH = "../.data/logs/worker.jsonl"
uv run --no-sync travel-partner-worker
```

To start the opt-in local observability stack with host-run processes (Prometheus `127.0.0.1:9090`, Loki `127.0.0.1:3100`, logs-only Alloy `127.0.0.1:12345` tailing `./.data/logs/*.jsonl` and the shared `tp_app_logs` container volume, Grafana `127.0.0.1:3000` with anonymous auth disabled):

```powershell
docker compose -f docker-compose.yml -f docker-compose.observability.yml up -d
```

To run the containerized application profile together with the local observability stack (containerized `api` and `worker` write rotated JSONL logs to the shared `tp_app_logs` volume, which Alloy tails into Loki):

```powershell
docker compose -f docker-compose.yml -f docker-compose.observability.yml --profile app up --build -d
```

## Mobile Shell Commands (`apps/mobile`)

Install locked dependencies with `pnpm@9.15.4`:

```powershell
corepack pnpm --dir apps/mobile install --frozen-lockfile
```

Verify Expo config, generated TypeScript OpenAPI contract drift, TypeScript types, and Jest/RNTL tests (including shared money/time conformance fixtures):

```powershell
$env:EXPO_NO_TELEMETRY = "1"
corepack pnpm --dir apps/mobile exec expo config --json | Out-Null
corepack pnpm --dir apps/mobile run check:api-drift
corepack pnpm --dir apps/mobile run typecheck
corepack pnpm --dir apps/mobile test
corepack pnpm --dir apps/mobile run check:bundle:android
```

Regenerate `contracts/generated/openapi.d.ts` after intentional backend OpenAPI changes (never edit the generated file manually):

```powershell
corepack pnpm --dir apps/mobile run generate:api
```

Note: core development (`docker compose up -d`) stays completely independent of both the containerized `app` profile and the observability overlay, local default `TP_TRUSTED_HOSTS` includes `host.docker.internal` for Docker-based Prometheus scraping (rejected in staging/production), and local storage (`TP_STORAGE_PROVIDER=local`) runs without AWS or Supabase credentials. Mobile Jest/RNTL checks do not substitute for Android emulator or iOS native device verification required before Gate A.
