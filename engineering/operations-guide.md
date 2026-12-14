# TravelPartner Operational Guide (`FND-14`)

This guide covers clean-clone setup, runtime profiles, database migrations, object storage adapter switching, mobile contract regeneration, and secret rotation for the TravelPartner foundation (`FND-01`–`FND-14`).

## 1. Prerequisites and Zero-AWS Baseline

The full backend, worker, PostgreSQL/PostGIS database, local object storage, local observability overlay, and mobile contract checks run locally **without AWS credentials, Supabase credentials, or cloud provisioning**.

Required local toolchain:

- `uv` with locked CPython `3.14.3` standard GIL (`backend/.python-version`, `backend/uv.lock`)
- Docker Desktop / Docker Compose (PostgreSQL 17 + PostGIS 3.5, non-root backend image, opt-in observability stack)
- Node.js 22 with Corepack and `pnpm@9.15.4` (`apps/mobile/package.json`, `apps/mobile/pnpm-lock.yaml`)

Verify the locked backend runtime from `backend/`:

```bash
uv sync --locked
uv run --no-sync python -c "import sys; assert sys.version_info[:2] == (3, 14); assert sys._is_gil_enabled() is True"
```

Verify the locked mobile toolchain from repository root:

```bash
corepack pnpm --dir apps/mobile install --frozen-lockfile
```

## 2. Runtime Profiles and Port Map

All published local host ports bind strictly to loopback `127.0.0.1` so internal endpoints (`/metrics`, Prometheus, Loki, Alloy, PostgreSQL) are never exposed on LAN interfaces by default.

| Profile | Command (repo root) | Services Started | Notes |
| --- | --- | --- | --- |
| `core` (default) | `docker compose up -d --wait` | `postgres` (`127.0.0.1:5432`) | Lightweight daily backend dev; run API/worker directly on host with `uv`. |
| `app` (containerized) | `docker compose --profile app up --build -d` | `postgres`, one-shot `migrate`, `api` (`127.0.0.1:8000`), `worker` (`127.0.0.1:9101`) | Runs hardened non-root image (`10001:10001`, `read_only`, `cap_drop: ALL`, `no-new-privileges`). |
| `observability` (host apps) | `docker compose -f docker-compose.yml -f docker-compose.observability.yml up -d` | `postgres` + `prometheus` (`:9090`), `loki` (`:3100`), `alloy` (`:12345`), `grafana` (`:3000`) | Opt-in telemetry overlay (~1.5–2 GB RAM design budget). Set `TP_LOG_FILE_PATH` on host apps to `../.data/logs/api.jsonl` and `../.data/logs/worker.jsonl`. |
| `app` + `observability` | `docker compose -f docker-compose.yml -f docker-compose.observability.yml --profile app up --build -d` | Full containerized app + full telemetry stack | Containerized `api` and `worker` write JSONL logs to shared volume `tp_app_logs`, tailed read-only by Alloy into Loki. |

Containerized backend image details (`backend/Dockerfile`):

- Build context is strictly `./backend` (`docker build -t travel-partner-backend:local ./backend`).
- `backend/.dockerignore` uses a default-deny allowlist (`*` first) so tests, scripts, `.env`, `.git`, `.data`, and local working folders are never sent to the Docker build context.
- API, worker, and Alembic share the same image with different entrypoints:
  - API (default): `travel-partner-api`
  - Worker: `travel-partner-worker`
  - Migration CLI: `alembic upgrade head`

## 3. Configuration Precedence and Environment Rules

Settings are split by process privilege in `backend/src/travel_partner/bootstrap/config.py`:

- `AppSettings`: FastAPI HTTP process (never loads `TP_DB_MIGRATOR_URL`).
- `WorkerSettings`: background worker process (never loads `TP_DB_MIGRATOR_URL` or HTTP/CORS settings).
- `MigratorSettings`: Alembic CLI only (`TP_DB_MIGRATOR_URL`, `TP_DB_CONNECT_TIMEOUT_SECONDS`); never requires API auth or object storage secrets.

Precedence order: **explicit overrides > process environment variables > local-only `.env` > typed defaults**.

Mandatory environment invariants enforced at startup (fail-fast with sanitized `SettingsValidationError`):

1. **Dotenv restriction**: `.env` auto-loading is allowed only when `TP_ENVIRONMENT=local`. In `staging` and `production`, settings must come strictly from process environment / secret manager injection.
2. **Staging/production guardrails**:
   - `TP_DEBUG=false` is mandatory.
   - `TP_DATABASE_ENABLED=true` with a valid `postgresql+psycopg://` `TP_DATABASE_URL` is mandatory.
   - `TP_AUTH_ENABLED=true` with HTTPS `TP_AUTH_ISSUER`, `TP_AUTH_JWKS_URL`, and non-empty `TP_AUTH_AUDIENCE` is mandatory.
   - `TP_TRUSTED_HOSTS` must specify explicit deployment hostnames (wildcards, `testserver`, `host.docker.internal`, and loopback-only lists are rejected).
   - `TP_CORS_ORIGINS` rejects wildcards and non-HTTPS origins outside `local`.
   - `TP_TRUSTED_PROXY_CIDRS` rejects wildcard ranges (`0.0.0.0/0`, `::/0`).
   - `TP_STORAGE_PROVIDER=local` is rejected in `staging` and `production`; configure `supabase` or `s3`.
3. **Readiness honesty**: When `TP_DATABASE_ENABLED=false` locally, `GET /health/live` returns `200`, while `GET /health/ready` returns `503` with `code="READINESS_UNWIRED"` and `GET /api/v1/me` returns `503` with `code="AUTH_NOT_CONFIGURED"` when `TP_AUTH_ENABLED=false`.

Start from `backend/.env.example` for local host development; never commit `.env` or real credentials.

## 4. Database Bootstrap and Alembic Migrations

### 4.1. Strict Role Separation (`ADR-003`, `ADR-007` Candidate 1)

`infra/postgres/init/01-roles.sql` (fresh volumes) and `backend/scripts/bootstrap_test_db.py` (repeatable fresh or existing-volume bootstrap) provision three isolated non-superuser roles:

| Role | Attributes | Schema Privileges | Intended Caller |
| --- | --- | --- | --- |
| `tp_migrator` | `LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS` | `USAGE, CREATE` on `public` (table and worker-function owner) | Alembic CLI / one-shot `migrate` release job ONLY |
| `tp_app` | `LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS` | `USAGE` on `public`; default DML (`SELECT, INSERT, UPDATE, DELETE`) on app tables except append-only `audit_events` (`SELECT, INSERT` only); zero access to `job_schedules`, `tzdb_audit_checkpoints`, or worker `SECURITY DEFINER` functions | FastAPI API process ONLY |
| `tp_worker` | `LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS` | `USAGE` on `public`; **zero** `ALTER DEFAULT PRIVILEGES`; explicit allowlist ONLY: `SELECT, INSERT, UPDATE` on `outbox_messages`, `job_records`, `job_schedules`; append-only `SELECT, INSERT` on `audit_events` and `tzdb_audit_checkpoints`; `SELECT` on `alembic_version`; `EXECUTE` on the exact five `tp_migrator`-owned worker `SECURITY DEFINER` functions. Zero direct table access to domain, auth, or private tables. | `travel-partner-worker` daemon and audited DLQ/schedule operator CLI ONLY |

Runtime processes validate their database role at startup (`AppSettings` rejects `tp_worker`/`tp_migrator`/`postgres`; `WorkerSettings` + `validate_worker_database_role` reject `tp_app`/`tp_migrator`/`postgres` or privileged role attributes) and never run migrations automatically during startup.

#### Repeatable Existing-Volume Bootstrap for `tp_worker`

Because Docker `docker-entrypoint-initdb.d/01-roles.sql` runs only on brand-new PostgreSQL data volumes, existing volumes upgrading to Migration `20261209_0008` must create `tp_worker` idempotently **before** running `alembic upgrade head` (from `backend/`):

```bash
# Bootstrap/verify roles on an existing volume targeting only the intended database(s):
uv run --no-sync python scripts/bootstrap_test_db.py --databases travel_partner_test --roles-only
```

In staging/production, provision `tp_worker` with managed secret-store credentials via the DBA role-provisioning runbook with identical least-privilege attributes (`LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS`, zero default privileges).

### 4.2. Applying Migrations and Verifying Schema Manifest

1. Ensure PostgreSQL/PostGIS is running (`docker compose up -d --wait`).
2. Run Alembic online with `TP_DB_MIGRATOR_URL` only (from `backend/`):

```bash
export TP_DB_MIGRATOR_URL="postgresql+psycopg://tp_migrator:tp_migrator_local_dev@127.0.0.1:5432/travel_partner"
uv run --no-sync alembic upgrade head
uv run --no-sync alembic current
```

3. Preview SQL offline before applying to staging/production (from `backend/`):

```bash
uv run --no-sync alembic upgrade head --sql
```

4. Confirm the applied revision matches `backend/src/travel_partner/platform/schema_manifest.json` (currently `20261214_0010`). Whenever a new migration is created, update `schema_manifest.json` in the same commit so `GET /health/ready` accepts the expected schema revision without drift.
5. **Periodic schedules and `R1.2-B3` production enablement / rollback**: Migration `20261209_0008` seeds the four R1.2 periodic schedules (`trip.lifecycle.catchup_sweep`, `sync.changes.compact`, `temporal.tzdb_upgrade_audit`, `retention.purge_expired_operational_records`) with `enabled = false` at migration time. On startup, the `R1.2-B3` worker registers all five real production handlers (`trip.lifecycle.transition` plus the four maintenance schedules) **before** idempotently reconciling `job_schedules.enabled` against `TP_WORKER_ENABLED_SCHEDULES` (defaulting to all four canonical schedules) while preserving existing `next_run_at`, `last_run_at`, and active lease state. To pause schedules safely for rollback or maintenance, set `TP_WORKER_ENABLED_SCHEDULES=none` (or omit specific keys) before restarting, or run `travel-partner-worker schedules pause <schedule_key> --reason "..."`. Declared R1.3 reminder/tzdb-review outbox intents are held durably without fake handlers and exposed on `outbox_deferred_held_messages{event_type}`.
6. **DLQ & schedule CLI operator configuration**: Leave `TP_WORKER_OPERATOR_ALLOWLIST` and `TP_WORKER_OPERATOR_IDENTITY` unset in normal daemon environments (fail-closed). Provision them strictly inside audited operator maintenance sessions when running `travel-partner-worker dlq list|replay|discard` or `travel-partner-worker schedules list|enable|pause`.
7. Production migration rules:
   - Migrations are immutable once released and run **forward-only** in staging/production.
   - Breaking column/table changes follow **expand -> migrate/backfill -> contract** so older mobile clients and rolling API instances remain compatible during deployment.
   - PostGIS extension-owned tables (`spatial_ref_sys`, etc.) are automatically filtered out of Alembic autogenerate diffs via `load_extension_owned_relations` in `backend/migrations/env.py`.

### 4.3. Isolated Integration Test Database

Integration tests refuse to run against the shared `travel_partner` dev database. Bootstrap and run against `travel_partner_test` (from `backend/`):

```bash
uv run --no-sync python scripts/bootstrap_test_db.py
uv run --no-sync pytest -m integration -v
```

## 5. Object Storage Adapter Switching and AWS Exit Plan

All file access uses the provider-neutral `ObjectStorage` port (`backend/src/travel_partner/core/storage.py`) and composition-root factory (`backend/src/travel_partner/platform/storage/factory.py`).

### 5.1. Provider Configuration Matrix

| Provider (`TP_STORAGE_PROVIDER`) | Permitted Environments | Required Configuration | Credential Mechanism | Current Verification Status |
| --- | --- | --- | --- | --- |
| `local` (default) | `local` only (rejected in `staging`/`production`) | `TP_STORAGE_LOCAL_ROOT` (default `.data/objects`) | Local filesystem permissions (dummy dev data only) | **Verified locally** (unit + conformance + container stack) |
| `supabase` (non-AWS managed baseline) | `local`, `staging`, `production` | `TP_SUPABASE_URL` (HTTPS), `TP_SUPABASE_STORAGE_BUCKET` (private bucket), `TP_SUPABASE_STORAGE_KEY` (`SecretStr`) | Server-side secret injected via environment/secret store; never exposed to mobile | **Local/contract verified; cloud provider live unverified** |
| `s3` (optional AWS adapter) | `local`, `staging`, `production` | `TP_S3_BUCKET`, `TP_S3_REGION`; optional `TP_S3_ENDPOINT_URL`, `TP_S3_ADDRESSING_STYLE`, `TP_S3_SSE` (`AES256` or `aws:kms` + `TP_S3_KMS_KEY_ID`) | AWS SDK default credential provider chain ONLY (SSO/assume-role locally, container/instance IAM role in AWS); static IAM keys are forbidden | **Local/contract verified; cloud provider live unverified** |

Common bounded settings: `TP_STORAGE_MAX_OBJECT_BYTES` (default `10000000`, 10 MB) and `TP_STORAGE_SIGNED_URL_TTL_SECONDS` (`1`–`300`, default `60`).

### 5.2. Non-Negotiable Switching Invariants

- **No silent runtime failover**: If `supabase` or `s3` is misconfigured or unreachable, `build_object_storage()` and runtime calls fail explicitly with structured errors. The application never falls back silently to local plaintext storage.
- **Locator immutability**: Persisted object locators record `(provider, namespace, object_key, provider_version, sha256)`. Changing `TP_STORAGE_PROVIDER` only changes the target for **new** uploads; existing objects continue reading from their recorded locator until explicitly migrated.
- **No AWS lock-in**: Disabling AWS requires only selecting `TP_STORAGE_PROVIDER=supabase` (for managed non-AWS) or `local` (for local dev) and completing the controlled migration procedure below for any objects already stored on S3.

### 5.3. Controlled Provider Migration and AWS Exit Procedure

Never switch production object storage by flipping one environment variable and abandoning existing objects. Follow these seven controlled steps:

1. **Pre-check**: Confirm target bucket is private, encrypted at rest, TLS-enforced, and has sufficient capacity/quotas. Inventory all source locators, sizes, SHA-256 checksums, versions, and deletion tombstones.
2. **Verified copy**: Copy immutable object versions to the destination using a resumable, idempotent migration ledger; verify exact byte size and SHA-256 digest on every copied object before marking it verified.
3. **Bounded dual-read**: Route reads to verified destination locators only; keep unverified objects reading from the source. Authorization checks run before any storage read — never bypass ACL errors by retrying on another provider. Do not enable blind dual-write.
4. **Cutover**: Pause uploads briefly (or run a final delta pass), switch `TP_STORAGE_PROVIDER` for new uploads, and update migrated locators transactionally with optimistic version checks.
5. **Post-cutover verification**: Smoke-test authorized download, short-TTL signed URL generation, access revocation, and backup/restore against the destination.
6. **Rollback window**: Retain source objects intact during the recovery window so migrated locators can revert if needed; any newly uploaded destination objects must keep their destination locator or be verified-copied back before reverting.
7. **Decommission**: After acceptance and recovery window expiry, purge source objects, versions, and incomplete multipart uploads according to retention policy, verify AWS billing/residual resources, and preserve deletion tombstones so restoring an older database backup cannot resurrect purged files.

> **Before any live AWS trial**: Verify real AWS account plan (Free vs Paid), actual credit balance, exact expiry date, eligible services/regions, and cost estimates in the AWS Billing console first. Reserve exit/transfer headroom and complete exit migration well before credit/plan expiration.

## 6. Mobile Shell and Cross-Language Contract Operations (`apps/mobile`)

The mobile client (`apps/mobile`) communicates with the backend strictly through the generated OpenAPI contract (`contracts/generated/openapi.d.ts`) and cross-language JSON conformance fixtures (`contracts/conformance/money-v1.json`, `contracts/conformance/time-v1.json`).

### 6.1. Updating Backend HTTP Contracts

Whenever backend FastAPI routes or schemas change intentionally:

```bash
# 1. Regenerate deterministic backend OpenAPI snapshot
cd backend
uv run --no-sync python scripts/export_openapi.py

# 2. Regenerate TypeScript OpenAPI types (never hand-edit contracts/generated/openapi.d.ts)
cd ..
corepack pnpm --dir apps/mobile run generate:api

# 3. Verify zero drift across both sides and run full checks
cd backend
uv run --no-sync python scripts/export_openapi.py --check
cd ..
corepack pnpm --dir apps/mobile run check:api-drift
corepack pnpm --dir apps/mobile run typecheck
corepack pnpm --dir apps/mobile test
corepack pnpm --dir apps/mobile run check:bundle:android
```

### 6.2. Expo Build-Time Environment Rules

Expo only inlines `EXPO_PUBLIC_*` environment variables when read via **direct property access** (`process.env.EXPO_PUBLIC_*`), as implemented in `apps/mobile/src/bootstrap/config.ts`:

- `EXPO_PUBLIC_ENVIRONMENT` (`local` | `staging` | `production`, defaults to `local`)
- `EXPO_PUBLIC_API_BASE_URL` (defaults to `http://127.0.0.1:8000` in `local`; HTTPS required outside local loopback hosts `localhost`, `127.0.0.1`, `::1`, `10.0.2.2`)
- `EXPO_PUBLIC_AUTH_BASE_URL` (ordinary Supabase Auth GoTrue base URL; defaults to `http://127.0.0.1:8001/auth/v1` in `local`; HTTPS required outside local loopback hosts)
- `EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY` (public Supabase publishable `sb_publishable_*` or legacy `anon` JWT key sent in `apikey` header strictly to `EXPO_PUBLIC_AUTH_BASE_URL` and never to FastAPI; defaults to `local-dev-publishable-key` in `local`; `sb_secret_*`, legacy `service_role`/non-`anon` JWTs, and unrecognized keys are rejected before Expo bundling and at runtime)
- `EXPO_PUBLIC_AUTH_REDIRECT_URL` (auth recovery/confirmation callback URI, defaults to `travelpartner://auth/callback`)
- `EXPO_PUBLIC_HTTP_TIMEOUT_MS` (positive integer milliseconds, defaults to `5000`)

Never place backend secrets, Supabase service keys, or AWS credentials in `EXPO_PUBLIC_*` variables or the mobile bundle.

## 7. Secret and Credential Rotation Hygiene

Rotate credentials with zero downtime and zero secrets in Git, logs, or container images:

1. **PostgreSQL (`tp_app` / `tp_worker` / `tp_migrator`)**: Rotate password in secret manager -> deploy updated `TP_DATABASE_URL` to API (`tp_app`) and worker (`tp_worker`) instances -> verify API `GET /health/ready` returns `200`, worker `GET /health/live` returns `200`, and worker poll timestamps advance across `scheduler`/`dispatcher`/`runner` -> rotate `TP_DB_MIGRATOR_URL` in CI/release runner -> revoke old passwords.
2. **OIDC / JWT Signing Keys (JWKS)**: Publish new public key (`kid`) in IdP JWKS endpoint -> sign new tokens with new `kid` -> API `JwksTokenVerifier` automatically refreshes on unknown `kid` within `TP_AUTH_JWKS_REFRESH_COOLDOWN_SECONDS` (default 30s) and refreshes periodically via `TP_AUTH_JWKS_TTL_SECONDS` (default 300s) -> retire old public key only after maximum access-token lifetime + `TP_AUTH_CLOCK_SKEW_SECONDS` (default 30s).
3. **Supabase Storage Key**: Rotate secret in Supabase / secret store -> update `TP_SUPABASE_STORAGE_KEY` on API and worker -> verify upload/head/signed-URL smoke -> revoke previous key.
4. **AWS S3 Access**: Short-lived credentials rotate automatically through IAM role / SSO sessions via the AWS SDK default credential provider chain.
5. **Grafana Admin Credentials**: `TP_GRAFANA_ADMIN_USER` / `TP_GRAFANA_ADMIN_PASSWORD` (`GF_SECURITY_ADMIN_USER` / `GF_SECURITY_ADMIN_PASSWORD`) are **first-run bootstrap settings only** — changing `TP_GRAFANA_ADMIN_PASSWORD` and recreating the container against an existing `tp_grafana_data` volume leaves the previous password active in Grafana's persisted database. To rotate an existing Grafana admin password:
   - **UI**: Sign in as admin -> Administration -> Users and access -> Users -> select the admin account -> Change password; OR
   - **HTTP API**: Call `PUT /api/user/password` as the authenticated admin with `{"oldPassword": "<current>", "newPassword": "<new>", "confirmNew": "<new>"}` (or `PUT /api/admin/users/<id>/password`); OR
   - **Grafana CLI** (against the running container and persisted volume, passing the password via stdin so it stays out of shell arguments):
     ```bash
     docker compose -f docker-compose.yml -f docker-compose.observability.yml exec -T grafana \
       grafana cli admin reset-admin-password --password-from-stdin
     ```
   - After rotating in Grafana's database, verify the old password returns `401` and the new password returns `200` on `GET /api/user`, then update `TP_GRAFANA_ADMIN_PASSWORD` in your secret store so fresh rebuilds also bootstrap with the rotated credential. Keep `GF_AUTH_ANONYMOUS_ENABLED=false` and `GF_USERS_ALLOW_SIGN_UP=false`.

Related operational documents:

- [Reliability Primitives Contracts](reliability-contracts.md)
- [Monitoring and Alerts Runbook](runbooks/monitoring-and-alerts.md)
- [Failure Modes and Recovery Runbook](runbooks/failure-recovery.md)
- [R1.0-B6 Physical Android E2E & Live Supabase Runbook](r1-0-b6-runbook.md)
- [BASE-READY Evidence and Gate A Handoff](base-ready-evidence.md)
