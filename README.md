# TravelPartner Backend

Python/FastAPI modular monolith backend for TravelPartner.

## Current Foundation Scope

This repository implements foundation **Batch A + Batch B + Batch C (`FND-01`–`FND-08`)**:
- `FND-01`: CPython 3.14 (standard GIL) package layout, locked `uv` dependencies, Ruff, strict `mypy`, `pytest`, layer-boundary checks, fast CI, and always-on local-path hygiene guard.
- `FND-02`: Typed `TP_` configuration registry (`AppSettings`, `WorkerSettings`, `MigratorSettings`), precedence (`override > process env > local-only .env > defaults`), fail-fast staging/production validation, sanitized startup errors and secret redaction, application factory, and process lifespan.
- `FND-03A` & `FND-03B` (`FND-03`): FastAPI HTTP shell, server-generated `X-Request-ID`, validated `X-Correlation-ID`, trusted-host/CORS/proxy-trust enforcement, allowlisted JSON access logging, RFC 9457 `application/problem+json` error mapping with strict validation redaction, `GET /health/live`, `GET /health/ready` wired to bounded PostgreSQL connectivity + build-packaged Alembic schema manifest checks (returning `503 READINESS_UNWIRED` when DB is disabled), and deterministic OpenAPI contract (`contracts/openapi.json`).
- `FND-04`: Pure `Principal`, `TokenVerifier`, `Authorizer`/`DenyByDefaultAuthorizer`, asymmetric RS256/ES256 `JwksTokenVerifier` with TTL cache and cooldown-bounded key rotation, fail-closed Bearer dependency (`503 AUTH_NOT_CONFIGURED` when auth is disabled), and `GET /api/v1/me`.
- `FND-05`: Local PostgreSQL 17 / PostGIS 3.5 stack with isolated `tp_migrator` and least-privilege `tp_app` roles (`NOSUPERUSER`, `NOBYPASSRLS`, no DDL), SQLAlchemy 2.1 async + `psycopg` 3 engine/session factory, cancellation-safe `SqlAlchemyUnitOfWork`, Alembic migrations isolated to `MigratorSettings`, and packaged `schema_manifest.json`.
- `FND-06`: Transactional idempotency ledger (`UNIQUE(actor_id, operation_id)` with server-derived actor keys, >=180-day retention), RFC 8785 (JCS) canonical command fingerprinting with strict float/duplicate-key/unknown-field rejection, fenced `IN_PROGRESS -> COMPLETED` UoW commits, retryable `409 IDEMPOTENCY_IN_PROGRESS` (`Retry-After`), `409 IDEMPOTENCY_MISMATCH`, and mandatory authorization re-checks before replay.
- `FND-07`: Transactional append-only `audit_events` writer (`AuditWriter`) committed inside the enclosing UoW with allowlisted, redacted metadata and PostgreSQL `tp_app` privilege enforcement (`SELECT, INSERT` only).
- `FND-08`: Transactional `outbox_messages`, separate `job_records` queue, idempotent `OutboxDispatcher`, PostgreSQL `FOR UPDATE SKIP LOCKED` leased `JobRunner` with lease-token fencing, exponential backoff with bounded jitter, unknown-handler quarantine to `DEAD_LETTER`, audited manual replay, and standalone worker process (`travel-partner-worker` / `python -m travel_partner.worker`). See `engineering/reliability-contracts.md`.

**Not yet implemented:**
- `FND-09`–`FND-14` (Local/Supabase/S3 storage adapters, Prometheus/Loki/Alloy/Grafana runtime, container harness, Expo mobile shell, operational runbooks)
- `BASE-READY` and `GATE-A-PASSED` gates

## Prerequisites

- [`uv`](https://docs.astral.sh/uv/)
- CPython 3.14 standard GIL (`backend/.python-version` pins `3.14.3`)
- Docker Desktop / Docker Compose (for local PostgreSQL 17 + PostGIS 3.5 integration tests)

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
uv run --no-sync mypy src tests scripts
uv run --no-sync pytest -m "not integration"
uv run --no-sync python scripts/export_openapi.py --check
```

Run real PostgreSQL/PostGIS integration tests against the isolated `travel_partner_test` database (never targets the shared `travel_partner` dev database):

```powershell
cd backend
uv run --no-sync python scripts/bootstrap_test_db.py
uv run --no-sync pytest -m integration -v
```

To regenerate the OpenAPI snapshot after intentional HTTP contract changes:

```powershell
cd backend
uv run --no-sync python scripts/export_openapi.py
```

To run the API locally (bind defaults to `127.0.0.1:8000`, access logging handled by structured JSON middleware):

```powershell
cd backend
uv run --no-sync travel-partner-api
```

To run the standalone background worker process locally (requires `TP_DATABASE_ENABLED=true` and `TP_DATABASE_URL` configured for the runtime `tp_app` role):

```powershell
cd backend
$env:TP_DATABASE_ENABLED = "true"
$env:TP_DATABASE_URL = "postgresql+psycopg://tp_app:tp_app_local_dev@127.0.0.1:5432/travel_partner"
uv run --no-sync travel-partner-worker
```
