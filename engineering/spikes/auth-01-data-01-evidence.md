# Sprint 0 Evidence Report: `AUTH-01` and `DATA-01`

| Attribute | Value |
| --- | --- |
| Spikes Covered | `AUTH-01` (P0, timebox 1.0 day) & `DATA-01` (P0, timebox 0.5 day), Max WIP 2 |
| Baseline | `BASE-READY` locally accepted at `a384cc6` |
| Prototype Commit | `7f64694` (plan `1992294`, initial ADR/report `586f577`, plus this near-zero EWKB/EWKT review fix) |
| Actual Verification Window | `2026-12-01 16:18–16:25 +07:00` & `2026-12-02 08:18–08:24 +07:00` (Windows host `win32`, CPython `3.14.3` standard GIL, PostgreSQL 17 / PostGIS 3.5 in Docker) |
| Spike Outcome | **`AUTH-01` PASS (R1 single-owner scope)** · **`DATA-01` PASS** · **`GATE-A-PASSED` STILL NOT PASSED** |
| Authoritative Decision | [ADR-003: PostgreSQL/PostGIS Data Access and Transaction-Local RLS](../adr/003-postgres-rls-and-data-access.md) |

## 1. Reproducible Verification Commands and Actual Results

All commands were executed against the isolated `travel_partner_test` database; the shared local development database (`travel_partner`) was verified untouched before and after the run (`DEV_DB_TABLES_BEFORE == DEV_DB_TABLES_AFTER == ['alembic_version', 'spatial_ref_sys']`).

| Check | Exact Command | Working Directory | Actual Time (`+07:00`) | Observed Result | Status |
| --- | --- | --- | --- | --- | --- |
| Backend lint & format | `uv run --no-sync ruff check src tests scripts migrations` & `ruff format --check src tests scripts migrations` | `backend/` | `2026-12-02 08:18` | `All checks passed!`, `83 files already formatted` | **PASS** |
| Cross-platform `mypy` | `uv run --no-sync mypy --platform linux src tests scripts` & `mypy --platform win32 src tests scripts` | `backend/` | `2026-12-02 08:18` | `Success: no issues found in 80 source files` (both Linux & Windows targets) | **PASS** |
| OpenAPI drift & repo hygiene | `uv run --no-sync python scripts/export_openapi.py --check` & `python scripts/check_repo_hygiene.py` | `backend/` | `2026-12-02 08:18` | `OpenAPI contract is up to date` (zero production API drift), `Repository hygiene guard passed.` | **PASS** |
| Fast backend suite (incl. `DbActorContext` unit tests) | `uv run --no-sync pytest -m "not integration" -q` | `backend/` | `2026-12-02 08:23` | `180 passed, 27 deselected in 9.09s` (includes 3 `test_db_actor_context.py` tests) | **PASS** |
| Full PostgreSQL 17 / PostGIS 3.5 integration suite (`AUTH-01` + `DATA-01` + foundation) | `uv run --no-sync python scripts/bootstrap_test_db.py` & `uv run --no-sync pytest -m integration -v` | `backend/` | `2026-12-02 08:23–08:24` | `27 passed, 180 deselected in 37.31s` (all 5 `AUTH-01`/`DATA-01` proofs including near-zero `(1e-10, 10.0)` / `(10.0, -1e-9)` / `(-1e-12, 1e-12)` cold-session EWKB + scientific-notation EWKT + API round-trips + all 22 foundation DB tests) | **PASS** |
| Shared `travel_partner` dev DB invariance | Query `pg_tables` (`schemaname='public'`) on `travel_partner` before and after `pytest -m integration` | `backend/` | `2026-12-02 08:24` | `['alembic_version', 'spatial_ref_sys']` before and after (`DEV_DB_UNTOUCHED_OK`; zero spike tables leaked; Docker restored stopped) | **PASS** |

To reproduce solely the `AUTH-01` / `DATA-01` proofs on a clean local checkout (with `docker compose up -d --wait` running):

```bash
cd backend
uv sync --locked
uv run --no-sync python scripts/bootstrap_test_db.py
uv run --no-sync pytest tests/unit/test_db_actor_context.py tests/integration/spike_auth_data_01 -v
```

## 2. Acceptance Criteria Traceability

| ID | Requirement | Verification Proof (`test_auth_01_and_data_01.py` / `test_db_actor_context.py`) | Result |
| --- | --- | --- | --- |
| `AC-AD-01` | Two accounts + minimal private resource with `UNIQUE`, `FK`, `CHECK`, `version`, and PostGIS `geometry(Point, 4326)` constraints | `test_data_01_constraints_postgis_repository_flush_and_uow_rollback`: proved duplicate `(issuer, external_subject)` rejected, blank title / non-`private` visibility / `version=0` / lon `181.0` / lat `95.0` / `SRID=3857` rejected, unknown FK and `ON DELETE RESTRICT` enforced, Unicode (`"Phở Thìn — Đà Nẵng"`) and `GeoPoint(106.7009, 10.7769)` round-tripped, stale `expected_version=99` blocked (`409 VERSION_CONFLICT`). | **PASS** |
| `AC-AD-02` | API ownership, deny-by-default authorization, and IDOR negative tests | `test_auth_01_api_two_accounts_ownership_deny_by_default_and_idor_negative`: proved `DenyByDefaultAuthorizer` rejects authenticated callers (`403`), real `JwksTokenVerifier` rejects missing/bad-signature/wrong-issuer tokens (`401 UNAUTHENTICATED`), unmapped JWT and unregistered action return `403 FORBIDDEN`, direct cross-account `require_authorized` raises `FORBIDDEN`, forged `owner_account_id` returns `422 VALIDATION_ERROR`, and Account B `GET`/`PATCH`/`DELETE` on Account A's resource ID return `404` with zero `secret_note` leakage while Account A's row stays intact. | **PASS** |
| `AC-AD-03` | Real PostgreSQL RLS defense-in-depth under `tp_app` | `test_auth_01_direct_postgres_rls_defense_in_depth_under_tp_app`: bypassed API/Authorizer with raw unfiltered SQL under `tp_app`; unset context and `DbActorContext.system("worker")` saw `0` rows and failed `INSERT` (`InsufficientPrivilege`); Account B saw only Account B's account/resource rows, affected `0` rows on cross-account `UPDATE`/`DELETE`, and failed forged-owner `INSERT` and ownership-reassignment `UPDATE` (`InsufficientPrivilege`). | **PASS** |
| `AC-AD-04` | Transaction-local context, pooled connection reuse (`pool_size=1`), and concurrent-task isolation | `test_auth_01_data_01_pooled_connection_reuse_and_concurrent_task_isolation`: proved all 7 consecutive transactions shared 1 identical `pg_backend_pid()` across commit, rollback, exception, and `asyncio.Task.cancel()` with zero GUC or row bleed; proved 18 concurrent `asyncio.gather` tasks on `pool_size=2` received 18 distinct `AsyncSession` instances and exact per-actor isolation. | **PASS** |
| `AC-AD-05` | Alembic migration, offline SQL, autogenerate zero diff, downgrade/re-upgrade, and `tp_app` privilege isolation | `test_data_01_alembic_migration_offline_sql_autogenerate_and_rollback`: proved `upgrade head`, offline `--sql` (including `geometry(Point, 4326)`, `ENABLE ROW LEVEL SECURITY`, `CREATE POLICY`), `alembic check` exit 0 without PostGIS noise, clean `downgrade base` + re-upgrade, `tableowner == 'tp_migrator'` & `relrowsecurity == True`, and `tp_app` rejected (`InsufficientPrivilege`) on `DISABLE ROW LEVEL SECURITY`, `DROP POLICY`, and `SET ROLE tp_migrator`. | **PASS** |
| `AC-AD-06` | Repository `flush()` + `AuditWriter` atomicity and dev DB untouched | `test_data_01_constraints_postgis_repository_flush_and_uow_rollback` + `DEV_DB_UNTOUCHED_OK`: proved rolled-back transaction leaves zero partial `spike_private_resources` or `audit_events` rows, and `travel_partner` dev DB remained unchanged. | **PASS** |
| `AC-AD-07` | English `ADR-003`, reproducible evidence report, prototype disposition, `ARCH-01`/`SYNC-01` implications, and `ARCH-01` prerequisites | Delivered in [ADR-003](../adr/003-postgres-rls-and-data-access.md) and this report, validated by `test_operational_handoff.py` and `check_repo_hygiene.py`. | **PASS** |

## 3. Notable Implementation Findings from Real Execution

1. **Prefer structural EWKB (`ST_AsEWKB` / `ST_GeomFromEWKB`) with explicit `type_=self` over text EWKT**: Returning bare `func.ST_AsEWKB(col)` without `type_=self` skips `UserDefinedType.result_processor()`, and PostGIS 3.5 emits scientific notation in text EWKT for near-zero coordinates (e.g., `SRID=4326;POINT(1e-10 10)`). Using `func.ST_GeomFromEWKB` + `func.ST_AsEWKB(col, type_=self)` decodes lossless IEEE-754 `float64` coordinates directly while validating the 2D Point + SRID `4326` header; `GeoPoint.from_ewkt()` also accepts exponent notation (`[eE][+-]?\d+`) for text diagnostics.
2. **Alembic reflection of PostGIS `geometry` without `GeoAlchemy2`**: PostgreSQL dialect reflection maps unrecognized `geometry` columns to `NullType`; a 3-line `compare_type` check in Alembic's `env.py` suppresses false-positive diffs while keeping strict type comparison active on all non-PostGIS columns.
3. **`psycopg` 3 nullable EWKT SQL parameters**: Passing `None` into `CASE WHEN :loc IS NULL ... ST_GeomFromEWKT(:loc)` raises `AmbiguousParameter`; casting explicitly (`ST_GeomFromEWKT(CAST(:loc AS text))`) resolves server-side parameter typing cleanly and returns `NULL` on null input.
4. **PostgreSQL default grants vs least-privilege `tp_app` tables**: Because `01-roles.sql` sets `ALTER DEFAULT PRIVILEGES FOR ROLE tp_migrator ... GRANT SELECT, INSERT, UPDATE, DELETE ... TO tp_app`, migrations restricting a table to fewer verbs (such as `spike_accounts` `SELECT, INSERT` only or `audit_events`) must explicitly `REVOKE ALL ... FROM PUBLIC, tp_app` before granting exact privileges.

## 4. Prototype Disposition

- **Promoted to production platform (`7f64694`)**:
  - `DbActorContext`, `bind_db_actor_context`, and `SqlAlchemyUnitOfWork(..., actor_context=...)` / `uow.bind_actor_context(...)` in `backend/src/travel_partner/platform/uow.py`.
  - `derive_external_identity_hash` and optional `AuthorizationRequest.owner_account_id` in `backend/src/travel_partner/core/auth.py`.
  - Fast unit test suite `backend/tests/unit/test_db_actor_context.py`.
- **Kept strictly test-isolated / disposable (`7f64694`)**:
  - `backend/tests/integration/spike_auth_data_01/` (`spike_accounts`, `spike_private_resources`, isolated `alembic_spike.ini` / `alembic_version_spike_auth_data_01`, spike repositories, ownership authorizer, minimal test-only FastAPI router, and integration tests).
  - Never mounted in `create_app(...)`, never present in `contracts/openapi.json` or production `alembic_version`, and torn down automatically after the test module finishes. Planned retirement: remove once real `R1.0` `accounts` and `trips` migrations and RLS tests land.

## 5. Remaining Gaps and Retained `BASE-READY` Risks

### Gaps Specific to `AUTH-01` / `DATA-01`

- Real R1 domain tables (`accounts`, `trips`, `documents`, `expenses`) do not exist yet; each must ship with its own RLS migration and positive/negative `tp_app` tests.
- Account registration, session/device revocation registry, remote logout, and soft-delete/purge remain in the `R1.0` Account slice and `OFFSEC-01`.
- R2 multi-member roles (`Owner`/`Editor`/`Member`/`Ghost`/`Selected`/`Public Share`) remain deferred to `AUTH-02`.
- `GeoAlchemy2` and spatial GiST query plan benchmarking remain deferred to `R1.1` (`ROUTE-01` / `MAP-01`).

### Retained `BASE-READY` (`a384cc6`) `NOT RUN` Items and Advisory Risks

All `BASE-READY` gaps and advisories documented in [BASE-READY Evidence](../base-ready-evidence.md#42-checks-not-run-and-known-gaps) remain explicitly open and unchanged:

- Live **Supabase Storage** and **AWS S3** cloud tests (`Local/contract verified; cloud provider live unverified`; no AWS resources provisioned or billing verified).
- **Remote GitHub Actions CI** run confirmation on GitHub `main`.
- Physical **Android / iOS** native Expo Development Builds and native TalkBack/VoiceOver / Dynamic Type checks.
- Native SQLite encryption (`OFFSEC-01`), offline sync engine (`SYNC-01`), production observability hardening (`LOAD-01` / TLS / Loki auth gateway), and pre-Gate-D coordinated backup/restore drill.
- Trivy advisory vulnerabilities recorded on `2026-12-01` (`79` OS CVEs in pinned `python:3.14.3-slim-trixie` base digest + `2` HIGH `cryptography==48.0.1` CVEs: `CVE-2026-69247`, `CVE-2026-69249` — tracked for dedicated security-patch PR before staging/production deploy).

## 6. Implications for `ARCH-01` and `SYNC-01`

- **`ARCH-01`**: Reuse `SqlAlchemyUnitOfWork` + `DbActorContext` directly on the walking-skeleton Trip prototype endpoints so mobile Bearer JWT -> API -> `tp_app` RLS -> PostgreSQL -> mobile SQLite is proven end-to-end with zero privileged mobile DB credentials.
- **`SYNC-01`**: Custom API command + outbox/change-feed queries naturally inherit `ADR-003` `tp_app` RLS scoping. Any PowerSync evaluation MUST explicitly audit how PowerSync sync rules replicate private rows and handle permission revocation/cache purge without weakening `ADR-003` guarantees.

## 7. Queued Next: `ARCH-01` Physical-Device Prerequisites

`ARCH-01` (P0, timebox 1.0 day — Walking Skeleton mobile -> API -> PostgreSQL -> SQLite -> telemetry on real hardware) is queued next. **Gate A remains NOT PASSED.** Before starting `ARCH-01`, confirm availability of:

1. **Physical Android device** with Developer Options + USB Debugging enabled and visible via `adb devices` on the host machine (or confirm an approved EAS cloud build + physical Android install path), plus **JDK 17 + Android SDK / Platform Tools** installed locally if building locally with `expo run:android`.
2. **Host-to-device network path**: Local LAN IP or secure tunnel reachable from the physical device for `EXPO_PUBLIC_API_BASE_URL` (note `apps/mobile/src/bootstrap/config.ts` enforces HTTPS outside local loopback hosts `localhost`, `127.0.0.1`, `::1`, `10.0.2.2` — ADB reverse port forwarding `adb reverse tcp:8000 tcp:8000` allows using `http://127.0.0.1:8000` cleanly in `local` mode over USB without relaxing production HTTPS checks!).
3. **Controlled OIDC/JWKS test issuer** reachable by the backend API so mobile sign-in uses real Bearer JWT verification without shipping static secrets in the mobile bundle.
4. **iOS physical-device / simulator plan** (macOS + Xcode or EAS cloud build + physical iOS device) tracked for Gate A / R1 release parity (cannot be executed natively on a Windows-only host).

Related documents:

- [AUTH-01 & DATA-01 Spike Plan](auth-01-data-01-plan.md)
- [ADR-003: PostgreSQL/PostGIS Data Access and RLS](../adr/003-postgres-rls-and-data-access.md)
- [BASE-READY Evidence and Gate A Handoff](../base-ready-evidence.md)
- [Operational Guide](../operations-guide.md)
