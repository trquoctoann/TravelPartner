# TravelPartner Backend

Python/FastAPI modular monolith backend for TravelPartner.

## Current Foundation Scope

This repository implements foundation **Batch A (`FND-01`, `FND-02`, `FND-03A`)**:
- `FND-01`: CPython 3.14 (standard GIL) package layout, `uv` lockfile, Ruff, strict `mypy`, `pytest`, layer-boundary checks, and fast CI workflow.
- `FND-02`: Typed `TP_` configuration registry (`AppSettings`, `WorkerSettings`, `MigratorSettings`), precedence (`override > process env > local-only .env > defaults`), fail-fast staging/production validation, secret redaction, application factory, and process lifespan (`httpx.AsyncClient` and UTC clock).
- `FND-03A`: FastAPI HTTP shell, server-generated `X-Request-ID`, validated `X-Correlation-ID`, trusted-host and CORS enforcement, allowlisted JSON access logging, RFC 9457 `application/problem+json` error mapping with strict validation redaction, `GET /health/live`, unwired `GET /health/ready` returning HTTP `503 READINESS_UNWIRED`, and deterministic OpenAPI export (`contracts/openapi.json`).

**Not yet implemented in Batch A:**
- `FND-03B` (PostgreSQL and Alembic schema revision readiness wiring — parent `FND-03` remains pending until `FND-03B` completes after `FND-05`)
- `FND-04` (JWT/JWKS verification and `/api/v1/me`)
- `FND-05`–`FND-14` (database/UoW, idempotency, audit, outbox/worker, storage adapters, Prometheus/Loki/Alloy/Grafana runtime, container harness, and mobile shell)

## Prerequisites

- [`uv`](https://docs.astral.sh/uv/)
- CPython 3.14 standard GIL (`backend/.python-version` pins `3.14.3`)

## Local Commands

Run all commands from `backend/`:

```powershell
cd backend
uv sync --locked
uv run --no-sync ruff check src tests scripts
uv run --no-sync ruff format --check src tests scripts
uv run --no-sync mypy src tests scripts
uv run --no-sync pytest
uv run --no-sync python scripts/export_openapi.py --check
```

To regenerate the OpenAPI snapshot after intentional HTTP contract changes:

```powershell
cd backend
uv run python scripts/export_openapi.py
```

To run the API locally (bind defaults to `127.0.0.1:8000`, access logging handled by structured JSON middleware):

```powershell
cd backend
uv run travel-partner-api
```
