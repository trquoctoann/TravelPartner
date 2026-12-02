# TravelPartner `BASE-READY` Evidence Review and Gate A Handoff (`FND-14`)

- **Actual verification wall-clock window**: `2026-12-01 15:28–15:53 +07:00` (Windows host `win32`, CPython `3.14.3` standard GIL, Node.js `v22` / `pnpm@9.15.4`, Docker Desktop Linux containers)
- **Verified baseline commits**: `6430cd5` (full DB/container/Trivy/mobile verification) and `a384cc6` (owner-accepted local `BASE-READY` baseline)
- **Timestamp policy note**: Git commit timestamps follow the project owner's historical schedule (`2026-09-20` onward, `+07:00`). All verification evidence below records **actual wall-clock execution timestamps** and was never backdated.

## 1. Milestone and Gate Verdict

| Milestone / Gate | Status | Basis |
| --- | --- | --- |
| `FND-01` – `FND-13` | **Accepted locally** | All backend, persistence, reliability, storage, observability, container/CI, and mobile shell work packages implemented, reviewed, and re-verified on `2026-12-01`. |
| `FND-14` | **Accepted locally** | Operational guide, monitoring/alerting runbook, failure-recovery runbook, wired Grafana `runbook_url` links, CI drift tests, and this `BASE-READY` evidence review were accepted locally at `a384cc6`. |
| `BASE-READY` | **Accepted (local development baseline at `a384cc6`)** | Owner accepted local development `BASE-READY` at `a384cc6` on `2026-12-01`; all documented `NOT RUN` items (live Supabase/AWS S3 cloud tests, remote GitHub Actions CI, physical mobile devices, TalkBack/VoiceOver) and advisory CVE risks remain retained and tracked below. |
| `GATE-A-PASSED` | **NOT PASSED** | Sprint 0 `AUTH-01` & `DATA-01` accepted locally at `bdd1e3d` ([ADR-003](adr/003-postgres-rls-and-data-access.md), [evidence](spikes/auth-01-data-01-evidence.md)); `SYNC-01` locally verified ([ADR-004](adr/004-sync-protocol-and-offline-engine.md), [evidence](spikes/arch-01-sync-01-evidence.md)); `ARCH-01` host Walking Skeleton verified but **physical-device exit criterion remains `NOT RUN / BLOCKED`**; remaining P0 spikes (`OFFSEC-01`, `ROUTE-01`, `TIME-01`, `MONEY-01`, `DOC-00`) still pending. |
| `R1.0 Walking Skeleton` | **PENDING** | Extends `BASE-READY` with the first end-to-end business slice (sign in -> create Trip -> server/local save -> offline read) and P0 ADRs. |

## 2. Work Package Status and Commit Traceability (`FND-01`–`FND-14`)

| Package | Scope Summary | Status | Key Commits (`main`) |
| --- | --- | --- | --- |
| `FND-01` | CPython 3.14 GIL runtime, `uv.lock`, Ruff, strict `mypy`, `pytest`, layer guards, hygiene guard | Done (accepted) | `9bee3bd`, `37c0795` |
| `FND-02` | Typed `TP_` settings (`AppSettings`/`WorkerSettings`/`MigratorSettings`), startup validation/redaction, app factory, lifespan | Done (accepted) | `4e1e918`, `65dedc7`, `0c2ec6b`, `49f5007` |
| `FND-03A` | HTTP shell, request/correlation IDs, CORS/trusted-host/proxy guards, RFC 9457 errors, `/health/live`, `503 READINESS_UNWIRED`, OpenAPI export | Done (accepted) | `061f331`, `b771d33`, `2ab80ba` |
| `FND-03B` | `/health/ready` wired to bounded PostgreSQL check + packaged Alembic `schema_manifest.json` (completes parent `FND-03`) | Done (accepted) | `ee9f25c` |
| `FND-04` | `Principal`, deny-by-default `Authorizer`, asymmetric RS256/ES256 `JwksTokenVerifier` with bounded cooldown/TTL, fail-closed `GET /api/v1/me` | Done (accepted) | `b3c7d4e`, `ac09cad`, `1be56c7` |
| `FND-05` | PostgreSQL 17 / PostGIS 3.5 stack, isolated `tp_migrator` vs least-privilege `tp_app`, async SQLAlchemy + `psycopg` 3 UoW, Alembic, `schema_manifest.json` | Done (accepted) | `07dc96f`, `d5edbe6`, `cbd15ab`, `c1215bb` |
| `FND-06` | Transactional idempotency ledger `UNIQUE(actor_id, operation_id)`, RFC 8785 (JCS) fingerprinting, fenced `IN_PROGRESS -> COMPLETED`, auth re-check on replay | Done (accepted) | `a1e274d`, `122ec7a`, `6d2a529`, `e3d6a85` |
| `FND-07` | Transactional append-only `audit_events` writer inside UoW, allowlisted metadata, `tp_app` `SELECT, INSERT` DB enforcement | Done (accepted) | `122ec7a`, `0c75eac` |
| `FND-08` | Separate `outbox_messages` and `job_records`, `FOR UPDATE SKIP LOCKED` lease-token fencing, backoff+jitter, `UNKNOWN_HANDLER` DLQ, audited manual replay, worker runtime | Done (accepted) | `122ec7a`, `a1dd41b`, `233b1b3` |
| `FND-09` | Provider-neutral `ObjectStorage` port, atomic create-only `LocalObjectStorage` (staging, SHA-256, junction/path containment, injective keys), `AuthorizedStorageService` | Done (accepted) | `c7be36a`, `305db7d` |
| `FND-10` | `SupabaseObjectStorage` (private baseline) & `S3ObjectStorage` (optional AWS, SDK default credential chain, zero silent fallback), 3-adapter conformance suite | Local/contract verified; cloud live unverified | `b6633cf` |
| `FND-11` | Isolated API & worker Prometheus registries, hardened JSONL logging + `handleError` redaction, opt-in Prometheus + logs-only Alloy + Loki TSDB v13 + Grafana overlay | Done (accepted) | `88da3c4`, `b5c36d4`, `24b138c`, `c0f3171` |
| `FND-12` | Digest-pinned non-root backend container image (`10001:10001`), hardened Compose `app` profile, 7-step container/Loki verification harness, backend CI + Trivy | Done (accepted) | `1aeafbf`, `ea148ff`, `a9035c7`, `c642a95` |
| `FND-13` | Shared money/time JSON conformance fixtures, Expo SDK 52 English mobile shell, generated TypeScript OpenAPI types (`openapi-typescript`), `openapi-fetch` transport, SQLite seam, Jest/RNTL tests, mobile CI | Done (accepted locally) | `2e8feff`, `0d84334`, `81ee2fc`, `3ff36ce`, `894222e`, `b69966f`, `3bf4717` |
| `FND-14` | Operational guide, monitoring & failure-recovery runbooks, Grafana alert `runbook_url` annotations + drift tests, `BASE-READY` evidence review & Gate A handoff | Done (accepted locally) | `e86ed28`, `6430cd5`, `f87492d`, `a384cc6` |

## 3. `BASE-READY` Gate Criteria Review

| Criterion | Verdict | Evidence / Reference |
| --- | --- | --- |
| Clean clone runs API, worker, and PostgreSQL without AWS; observability is opt-in with resource guidance | **PASS** | Default `docker compose up -d` starts PostgreSQL only; `--profile app` and `docker-compose.observability.yml` are opt-in; local storage uses `TP_STORAGE_PROVIDER=local` with zero AWS credentials; resource guidance (~1.5–2 GB RAM, 1–2 CPU cores design budget) documented in [Monitoring and Alerts Runbook](runbooks/monitoring-and-alerts.md#2-opt-in-resource-guidance-and-environment-boundaries). |
| Lockfiles, initial migrations, non-root container, and CI are reproducible | **PASS** | `uv sync --locked --offline` (57 packages), `pnpm install --frozen-lockfile` (`pnpm@9.15.4`), clean Alembic migrations (`20261009_0001` -> `20261025_0002`, idempotent 2x pass), clean `--no-cache` non-root `10001:10001` image build, and `.github/workflows/{repo-guard,backend-ci,mobile-ci}.yml`. |
| Both `FND-03A` and `FND-03B` pass (`FND-03` parent Done); readiness never returns false `200` | **PASS** | Verified in fast API tests (`503 READINESS_UNWIRED` when DB disabled), 5 real DB readiness tests (200 only on matching revision; 503 on DB down, pool timeout, missing/mismatched revision without DSN leak), and containerized stack probe. |
| Mandatory primitive tests actually ran; zero fixture-only path exposed in production | **PASS** | **177** fast backend tests + **22** real PostgreSQL 17 / PostGIS 3.5 integration tests + **27** mobile Jest/RNTL tests + 7-step container/Alloy/Loki smoke + live Grafana 11.5.2 provisioning & password-rotation check. Fake auth/storage doubles exist strictly under `tests/`. |
| No unresolved data-loss or secret-leak defects in built primitives | **PASS** | Verified startup error sanitization, RFC 9457 validation redaction, JSON log/exception & `handleError` stderr redaction, `tp_app` append-only audit privileges, fenced idempotency & worker lease tokens, `check_repo_hygiene.py`, and Trivy secret gate (`0` findings). |
| OpenAPI / generated client, error map, and dependency boundaries have drift checks | **PASS** | `export_openapi.py --check`, `check:api-drift`, `test_conformance_fixtures.py` + `contracts.conformance.test.ts` (`money-v1.json`, `time-v1.json`), `test_layer_boundaries.py`, `test_observability_config.py`, and `test_operational_handoff.py`. |
| Local / Supabase / S3 storage configuration is explicit; non-AWS Supabase baseline preserved; live status honestly stated | **PASS** | Verified in `config.py` (rejects `local` in staging/prod), `factory.py` (zero silent fallback), 3-adapter conformance suite, and [Operational Guide](operations-guide.md#5-object-storage-adapter-switching-and-aws-exit-plan). Cloud status explicitly recorded as **Local/contract verified; cloud provider live unverified**. |
| English operational handoff includes setup/test/migrate/run commands, real-time evidence, limitations, commit hashes, and Gate A handoff | **PASS** | Documented in `README.md`, [Operational Guide](operations-guide.md), [Monitoring and Alerts Runbook](runbooks/monitoring-and-alerts.md), [Failure Modes and Recovery Runbook](runbooks/failure-recovery.md), and this report. |
| Stage commits follow Conventional Commits, local identity, and local-doc hygiene | **PASS** | All commits use `trquoctoann <trquoctoann@gmail.com>`, Conventional Commits, and zero tracked files under local-only working directories (`check_repo_hygiene.py` and `repo-guard.yml`). |

## 4. Actual Verification Evidence (`2026-12-01 +07:00`)

### 4.1. Executed Checks (`PASS`)

| Category | Exact Command | Working Directory | Actual Time (`+07:00`) | Observed Result | Status |
| --- | --- | --- | --- | --- | --- |
| Locked Python & GIL | `uv sync --locked --offline` & `uv run --no-sync python -c "import sys; assert sys.version_info[:2] == (3, 14); assert sys._is_gil_enabled() is True"` | `backend/` | `2026-12-01 15:28` | `Resolved 57 packages`, `CPython 3.14.3 GIL=True` | **PASS** |
| Backend lint & format | `uv run --no-sync ruff check src tests scripts migrations` & `ruff format --check src tests scripts migrations` | `backend/` | `2026-12-01 15:52` | `All checks passed!`, `77 files already formatted` | **PASS** |
| Cross-platform `mypy` | `uv run --no-sync mypy --platform linux src tests scripts` & `mypy --platform win32 src tests scripts` | `backend/` | `2026-12-01 15:52` | `Success: no issues found in 74 source files` (both Linux and Windows targets) | **PASS** |
| OpenAPI & repo hygiene | `uv run --no-sync python scripts/export_openapi.py --check` & `python scripts/check_repo_hygiene.py` | `backend/` | `2026-12-01 15:52` | `OpenAPI contract is up to date`, `Repository hygiene guard passed.` | **PASS** |
| Backend fast test suite | `uv run --no-sync pytest -m "not integration" -q` | `backend/` | `2026-12-01 15:52` | `177 passed, 22 deselected in 8.40s` (unit, API, 3-adapter storage conformance, architecture, observability config, runbook/link & code-symbol drift, money/time fixtures) | **PASS** |
| PostgreSQL 17 / PostGIS 3.5 integration suite | `docker compose up -d --wait`, `python scripts/bootstrap_test_db.py`, `uv run --no-sync pytest -m integration -v` | repo root / `backend/` | `2026-12-01 15:32–15:33` | `22 passed, 176 deselected in 38.73s` against isolated `travel_partner_test` (migrations, UoW/cancellation, role least-privilege, readiness DB/manifest, idempotency races/crash/revoked replay, append-only audit, 2-process worker crash/lease recovery, DLQ replay, worker metrics DB snapshots) | **PASS** |
| Docker Compose configs | `docker compose config --quiet` (4 profiles: default, `--profile app`, observability, observability + `--profile app`) | repo root | `2026-12-01 15:30` | `COMPOSE_CONFIGS_OK (4/4)` | **PASS** |
| Pinned Prometheus & Alloy validation | `prom/prometheus:v3.2.1` `promtool check config` & `grafana/alloy:v1.7.5` `fmt` | repo root | `2026-12-01 15:30` | `SUCCESS: /etc/prometheus/prometheus.yml is valid`, `ALLOY_FMT_OK` | **PASS** |
| Live Grafana 11.5.2 provisioning, `runbook_url` & password rotation | Isolated ephemeral `grafana/grafana:11.5.2` with temporary persisted volume mounting `infra/observability/grafana/{provisioning,dashboards}` | repo root | `2026-12-01 15:31 & 15:52` | `GRAFANA_PROVISIONING_OK` + `GRAFANA_RUNBOOK_URL_OK rules=7 legacy_runbook=0` + `GRAFANA_PASSWORD_ROTATION_OK old=401 new=200` (via `grafana cli admin reset-admin-password --password-from-stdin` persisted across container recreation); `2` datasources, dashboard loaded, anonymous rejected (`401`), temp container & volume removed | **PASS** |
| Clean container build & 7-step stack + Loki smoke | `uv run --no-sync python scripts/verify_container_stack.py --no-cache --keep-image --image travel-partner-backend:base-ready-verify` | `backend/` | `2026-12-01 15:32–15:34` | `IMAGE_HYGIENE_OK 3.14.3 ['20261025_0002']`, Alembic upgrade 2/2 idempotent, hardened API live/ready/metrics/auth verified, worker polled DB & stopped cleanly (`exit 0`), Loki ingested containerized API & worker JSONL logs via Alloy, `CONTAINER_STACK_VERIFIED_OK`, zero leftover temp containers/volumes/networks | **PASS** |
| Pinned Trivy config & secret gates | `aquasec/trivy:0.62.1@sha256:fc10faf3...` `config` (`--severity HIGH,CRITICAL --exit-code 1`) & `image --scanners secret` (`--exit-code 1`) | repo root | `2026-12-01 15:34` | `0` HIGH/CRITICAL misconfigurations, `0` HIGH/CRITICAL secrets; temporary tarball and image removed (`CLEANUP_OK`) | **PASS** |
| Pinned Trivy advisory vuln report | `aquasec/trivy:0.62.1@sha256:fc10faf3...` `image --scanners vuln --severity HIGH,CRITICAL --ignore-unfixed --exit-code 0` | repo root | `2026-12-01 15:34` | Advisory only (non-blocking, mirrors CI): `79` fixed-available OS CVEs in pinned `debian 13.4` base digest + `2` HIGH (`0` CRITICAL) Python CVEs in `cryptography==48.0.1` (`CVE-2026-69247` fixed in `50.0.0`, `CVE-2026-69249` fixed in `49.0.0`) | **PASS (advisory tracked)** |
| Mobile locked dependency install | `corepack pnpm --dir apps/mobile install --frozen-lockfile` | repo root | `2026-12-01 15:30` | `Lockfile is up to date`, `Done in 1.8s` (`pnpm@9.15.4`) | **PASS** |
| Mobile config, contract drift, typecheck, tests & Android bundle | `EXPO_NO_TELEMETRY=1 expo config --json`, `check:api-drift`, `typecheck`, `pnpm test`, `check:bundle:android` | repo root (`apps/mobile`) | `2026-12-01 15:28–15:29` | Expo config valid, zero OpenAPI TS drift, `tsc --noEmit` clean, `4 suites / 27 passed` (0 `act(...)` or open-handle warnings), Android Metro/Hermes bundle `1,196` modules (`3,575,368 bytes` `.hbc`, temp export directory cleaned) | **PASS** |

### 4.2. Checks `NOT RUN` and Known Gaps

| Area | Status | Reason | Required Next Action / Target Gate |
| --- | --- | --- | --- |
| Live Supabase Storage cloud tests (`FND-10`) | **NOT RUN** (`Local/contract verified; cloud provider live unverified`) | No live Supabase project credentials or cloud provisioning in foundation phase. | Run live conformance smoke against a private Supabase test bucket with synthetic test data before staging/production Vault use. |
| Live AWS S3 cloud tests & AWS billing verification (`FND-10`) | **NOT RUN** (`Local/contract verified; cloud provider live unverified`) | No AWS credentials verified or AWS resources provisioned in foundation phase. | Verify actual AWS account plan, credit balance, expiry, and eligible services in Billing console before any AWS trial; run live S3 conformance smoke using SSO/assume-role only. |
| Remote GitHub Actions CI runs (`repo-guard`, `backend-ci`, `mobile-ci`) | **NOT RUN (by local agent)** | Local agent has no GitHub Actions UI/API readback; local equivalents executed. | Verify remote workflow runs pass on GitHub `main` after `FND-14` push. |
| Android emulator / physical Android device & iOS simulator / physical iOS device builds (`FND-13`, `ARCH-01`) | **NOT RUN** | Windows dev host without attached mobile devices or macOS/Xcode toolchain; Expo Metro/Hermes JS export verified instead. | Run Expo Development Build on a physical Android device (and iOS simulator/device via macOS or EAS) during `ARCH-01` before Gate A. |
| Native screen reader (TalkBack / VoiceOver) & Dynamic Type verification | **NOT RUN** | Requires live mobile OS execution; accessibility roles/labels verified in RNTL unit tests only. | Verify on real Android/iOS builds during `ARCH-01` and first feature slices. |
| Native SQLite encryption (`OFFSEC-01`, `DEC-02`) & full offline sync engine (`SYNC-01`, `DEC-01`) | **NOT IMPLEMENTED** | Explicitly deferred to Gate A P0 spikes; `apps/mobile` currently provides an unencrypted SQLite metadata lifecycle seam only. | Execute `OFFSEC-01` and `SYNC-01` spikes with real device evidence and record `ADR-004` / `ADR-006` before Gate A. |
| Domain-table PostgreSQL RLS policies (`AUTH-01`) | **NOT IMPLEMENTED** | No business domain tables exist yet in foundation; `tp_app` role attributes (`NOSUPERUSER`, `NOBYPASSRLS`) and transaction-local context isolation are proven in DB tests. | Prove domain-table RLS under `tp_app` pool context during `AUTH-01` and `R1.0` Account/Trip slice. |
| Container base OS & `cryptography` security-patch refresh | **ADVISORY OPEN** | Trivy advisory scan on `2026-12-01` observed `79` OS CVEs in pinned `python:3.14.3-slim-trixie` digest and `2` HIGH CVEs in `cryptography==48.0.1`. | Refresh pinned `python:3.14.3-slim-trixie` digest and upgrade `cryptography` in a dedicated tested security-patch PR before staging/production deployment. |
| Production observability hardening & sizing benchmark (`OBS-08`–`OBS-09`, `LOAD-01`) | **NOT IMPLEMENTED** | Local compose overlay runs on loopback with `auth_enabled: false` in Loki and unbenchmarked RAM/CPU estimates. | Add TLS ingress, Loki auth gateway, Grafana external auth/contact points, disk-pressure alerting, and `LOAD-01` series/RAM benchmark before staging/production release. |
| Coordinated PostgreSQL + ObjectStorage backup/restore drill | **NOT RUN** | Pre-R1 release operations milestone (Gate D). | Define RPO/RTO and rehearse coordinated restore + deletion-tombstone orphan reconciliation before Gate D. |

## 5. Next Phase Handoff: Gate A Discovery (Sprint 0) and First Vertical Slice

Do **not** expand into full R1 features before closing the three core architectural risks (offline sync, protected local device storage, and route/time/money domain correctness) under **Gate A**.

### 5.1. Recommended P0 Spike Sequence (Sprint 0, Max WIP 2)

1. **`ARCH-01` (P0)**: Run Expo Development Build -> FastAPI -> PostgreSQL -> SQLite -> telemetry on at least one physical Android device (sign in, create/read Trip prototype, reopen offline).
2. **`SYNC-01` (P0)**: Evaluate minimal custom API command + outbox/change-feed vs PowerSync (permission scoping, revoke/cache purge, duplicate/retry, tombstone, expired cursor full resync, conflict, cost/exit) -> record `ADR-004`.
3. **`OFFSEC-01` (P0)**: Prove encrypted SQLite + protected file cache key wrapping (OS secure keystore, restart, logout/session revoke, OS backup exclusion, lost/rooted device limits) on real hardware -> record `ADR-006`.
4. **`AUTH-01` & `DATA-01` (P0)**: Prove Account ownership, `Private` scope, deny-by-default authorization, and PostgreSQL RLS under `tp_app` pool context -> record `ADR-003`.
5. **`ROUTE-01`, `TIME-01`, `MONEY-01` (P0)**: Prove route `N-1` / Day-Trip / Waypoint / structural impact preview, three time bases + DST fold/gap + date-line, and minor-unit money + FX snapshot invariants with property tests -> record `ADR-005`.
6. **`DOC-00` (P0)**: Prove private storage access, short-TTL authorized download, cache key revoke, and zero secret log leakage on device -> feeds `ADR-006`.

### 5.2. Target Milestone After Gate A

Once P0 spikes pass and `ADR-002`–`ADR-006` are accepted:

- **Milestone `R1.0 Walking Skeleton` / First Vertical Slice**: `Sign in -> Create Trip -> Candidate Route -> Finalize Trip Leg & Transit -> Local Save -> Sync -> Offline View`, following slice Definition of Ready (linked BR/AC/NFR, UX loading/empty/error/offline/pending-sync/permission states, authorization & data classification, migration impact, and rollback strategy).

Related operational documents:

- [Operational Guide](operations-guide.md)
- [Monitoring and Alerts Runbook](runbooks/monitoring-and-alerts.md)
- [Failure Modes and Recovery Runbook](runbooks/failure-recovery.md)
- [Reliability Primitives Contracts](reliability-contracts.md)
