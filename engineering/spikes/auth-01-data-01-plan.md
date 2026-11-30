# Sprint 0 Spike Plan: `AUTH-01` and `DATA-01`

| Attribute | Value |
| --- | --- |
| Sprint / Gate | Sprint 0 — Gate A Technical Discovery (Max WIP: 2) |
| Active Spikes | `AUTH-01` (P0, timebox 1.0 day) & `DATA-01` (P0, timebox 0.5 day) |
| Baseline | `BASE-READY` locally accepted at `a384cc6` (`FND-01`–`FND-14`) |
| Queued Next | `ARCH-01` (P0, physical-device Walking Skeleton spike; prerequisites tracked below) |
| Out of Scope | Full Account/Trip business features, R2 group/Ghost/Public Share policies (`AUTH-02`), mobile sync engine (`SYNC-01`), native SQLite encryption (`OFFSEC-01`), cloud provisioning, production deployment, declaring `GATE-A-PASSED` |

## 1. Spike Questions

### `AUTH-01` (Timebox: 1.0 Day)

1. **Transaction-local actor binding**: Can `SqlAlchemyUnitOfWork` bind server-derived PostgreSQL transaction-local settings (`app.actor_id`, `app.actor_type`, `app.account_id`, `app.external_identity_hash`) using `set_config(..., true)` (`is_local=true`) so actor context never leaks across pooled connection reuse, rollbacks, task cancellations, or concurrent async tasks?
2. **Defense-in-depth PostgreSQL RLS under `tp_app`**: When tables are owned by `tp_migrator` and accessed at runtime solely by least-privilege `tp_app` (`NOSUPERUSER`, `NOBYPASSRLS`, non-owner), do PostgreSQL RLS policies enforce fail-closed isolation on `SELECT`, `INSERT`, `UPDATE`, and `DELETE` even if application SQL omits a `WHERE owner_account_id = ...` filter?
3. **API ownership, deny-by-default authorization, and IDOR resistance**: Across two real accounts and a minimal private resource served through FastAPI (`JwksTokenVerifier` -> internal account resolution -> deny-by-default `Authorizer` -> `SqlAlchemyUnitOfWork` -> Repository), are unregistered actions, cross-account IDOR requests, forged `owner_account_id` payloads, unauthenticated/invalid tokens, and unmapped identities rejected fail-closed without leaking private data?
4. **Role privilege isolation**: Does `tp_app` remain strictly unable to run DDL, disable RLS, alter policies, or escalate to `tp_migrator` (confirming mobile/API callers have zero privileged DB write paths)?

### `DATA-01` (Timebox: 0.5 Day)

1. **Relational & spatial constraints on PostgreSQL 17 / PostGIS 3.5**: Do SQLAlchemy 2.x async + `psycopg` 3 + PostgreSQL 17 / PostGIS 3.5 reliably enforce `UNIQUE`, `FOREIGN KEY ... ON DELETE RESTRICT`, `CHECK` constraints, optimistic `version` checks, Unicode text preservation, and `geometry(Point, 4326)` WGS-84 bounds?
2. **Alembic lifecycle with RLS & PostGIS**: Can a real Alembic migration under `tp_migrator` upgrade from a clean state, emit valid offline `--sql` (including `ENABLE ROW LEVEL SECURITY` and `CREATE POLICY`), pass `compare_metadata` autogenerate verification without PostGIS extension noise, and cleanly downgrade/re-upgrade?
3. **Repository & UoW atomicity**: Does a repository that strictly calls `flush()` (never `commit()`) keep multi-table writes (`spike_private_resources` + `audit_events`) atomic inside `SqlAlchemyUnitOfWork`, rolling back completely on constraint violation, raised exception, uncommitted exit, or task cancellation without leaking pooled connections?
4. **Spatial typing dependency choice**: Is a thin custom SQLAlchemy `TypeDecorator` for `geometry(Point, 4326)` sufficient for R1 foundation/early slices, or is `GeoAlchemy2` immediately required on CPython 3.14?

## 2. Minimal Prototype Scope and Isolation Boundary

To avoid polluting production runtime endpoints, `contracts/openapi.json`, `schema_manifest.json`, or the shared `travel_partner` development database:

- **Reusable production seam (candidate to promote)**:
  - `DbActorContext` + `bind_db_actor_context(session, context)` + optional `actor_context` parameter and `bind_actor_context(...)` method on `SqlAlchemyUnitOfWork` (`backend/src/travel_partner/platform/uow.py`).
  - Zero domain tables, zero new runtime API routes, zero changes to `contracts/openapi.json` or `contracts/generated/openapi.d.ts`.
- **Disposable spike prototype (strictly test-isolated under `backend/tests/integration/spike_auth_data_01/`)**:
  - Isolated Alembic migration chain (`version_table="alembic_version_spike_auth_data_01"`) executed solely against `travel_partner_test` under `tp_migrator`, creating and tearing down `spike_accounts` and `spike_private_resources` (owned by `tp_migrator`, `ENABLE ROW LEVEL SECURITY`, fail-closed policies).
  - Minimal `SpikeAccountRepository`, `SpikePrivateResourceRepository` (`flush()` only), explicit deny-by-default `OwnershipPolicyAuthorizer`, and a test-only FastAPI router mounted onto a test `create_app(...)` instance using real `JwksTokenVerifier` + controlled local JWKS keys.
  - Shared `travel_partner` development database remains completely untouched (`assert_safe_test_database_url` enforces `*_test` DB only).

## 3. Reused Foundation Code and Existing Evidence

This spike directly reuses accepted `BASE-READY` (`a384cc6`) primitives rather than rebuilding them:

- `Principal`, `Authorizer`, `DenyByDefaultAuthorizer`, `require_authorized`, `derive_actor_identity` (`backend/src/travel_partner/core/auth.py`)
- `JwksTokenVerifier` (`backend/src/travel_partner/platform/identity/jwks.py`) and `get_current_principal` (`backend/src/travel_partner/api/dependencies.py`)
- `create_app` (`backend/src/travel_partner/bootstrap/app.py`) and RFC 9457 error handling (`backend/src/travel_partner/api/errors.py`)
- `SqlAlchemyUnitOfWork` (`backend/src/travel_partner/platform/uow.py`), `AuditWriter` (`backend/src/travel_partner/platform/audit.py`), and Alembic extension filters (`backend/src/travel_partner/platform/database.py`)
- PostgreSQL 17 / PostGIS 3.5 driver compatibility and `tp_migrator` vs `tp_app` least-privilege evidence (`backend/tests/integration/test_driver_compatibility.py`, `test_db_uow_and_migrations.py`)

## 4. Acceptance Criteria

| ID | Criterion | Verification Method |
| --- | --- | --- |
| `AC-AD-01` | Two accounts (`Account A`, `Account B`) and a minimal private resource exist in isolated `travel_partner_test` with real `UNIQUE`, `FK`, `CHECK`, `version`, and PostGIS `geometry(Point, 4326)` constraints. | Integration test exercising valid creation + negative `IntegrityError`/`CheckViolation` and optimistic version conflict (`409 VERSION_CONFLICT`). |
| `AC-AD-02` | API enforces real JWT verification, deny-by-default authorization, server-derived ownership (`extra="forbid"` rejects client `owner_account_id`), and blocks cross-account IDOR (`GET`/`PATCH`/`DELETE`/list). | HTTP integration tests via `create_app(...)` + local JWKS + RS256 JWTs for Account A, Account B, unmapped identity, invalid token, and unregistered action. |
| `AC-AD-03` | PostgreSQL RLS under `tp_app` fails closed when context is unset or `system`, hides Account A's rows from Account B even on unfiltered `SELECT *`, blocks cross-account `UPDATE`/`DELETE`, and rejects forged-owner `INSERT` (`InsufficientPrivilege`). | Direct SQL queries executed under `tp_app` bypassing the API/Authorizer layer. |
| `AC-AD-04` | Transaction-local `set_config(..., true)` never leaks across reused connections on a `pool_size=1, max_overflow=0` pool (verified via identical `pg_backend_pid()`) across commit, rollback, exception, and `asyncio.Task.cancel()`, and isolates 16+ concurrent `asyncio.gather` tasks on a bounded pool. | Single-connection reuse test + multi-task concurrency test on PostgreSQL 17. |
| `AC-AD-05` | Spike Alembic migration runs under `tp_migrator` cleanly (`upgrade head`, offline `--sql`, `compare_metadata` zero diff without PostGIS noise, `downgrade base`, re-upgrade), and `tp_app` cannot disable RLS, drop policies, or run DDL. | Real Alembic CLI/API runs + `tp_app` privilege-escalation negative tests. |
| `AC-AD-06` | Repository `flush()` + `AuditWriter` stay atomic inside `SqlAlchemyUnitOfWork` (failed/uncommitted/cancelled transactions leave zero partial resource or audit rows), and `travel_partner` dev DB stays untouched. | Rollback/cancellation tests + isolated DB guard verification. |
| `AC-AD-07` | English `ADR-003` and reproducible evidence report document decision, remaining gaps, prototype disposition, implications for `ARCH-01`/`SYNC-01`, and `ARCH-01` physical-device prerequisites. | Tracked docs in `engineering/adr/` and `engineering/spikes/` validated by automated handoff/hygiene tests. |

## 5. Dependencies, Timebox Guardrails, and Replan Policy

- **Dependencies**: Local Docker PostgreSQL 17 / PostGIS 3.5 (`docker compose up -d --wait`) and isolated `travel_partner_test` bootstrapped via `backend/scripts/bootstrap_test_db.py`. No cloud credentials or mobile hardware required for `AUTH-01` / `DATA-01`.
- **Timeboxes**: `AUTH-01` <= 1.0 day; `DATA-01` <= 0.5 day (max WIP 2). If any criterion hits a runtime/driver incompatibility or missing environment prerequisite within the timebox, record the exact gap and replan explicitly in `ADR-003` and the evidence report rather than reducing acceptance criteria.

## 6. Queued Next: `ARCH-01` Prerequisites

`ARCH-01` (P0, 1.0 day — end-to-end mobile -> API -> PostgreSQL -> SQLite -> telemetry walking prototype on a physical device) is queued immediately after `AUTH-01` + `DATA-01`. It is **blocked on physical-device execution** and requires:

1. At least one physical Android device (USB debugging enabled, ADB visible on host) or Android emulator with Play/dev-build support, plus Android SDK / JDK 17 (or EAS Build account for cloud dev client builds).
2. For iOS native verification before Gate A / R1 release: macOS + Xcode (or EAS cloud build + physical iOS device / simulator).
3. Reachable host LAN / tunnel API endpoint (`EXPO_PUBLIC_API_BASE_URL`) and test OIDC/JWKS issuer configuration for mobile sign-in without shipping static secrets in the bundle.
4. `ADR-003` decision completed so `ARCH-01` uses the approved API-command + `tp_app` + transaction-local RLS pattern from day one.
