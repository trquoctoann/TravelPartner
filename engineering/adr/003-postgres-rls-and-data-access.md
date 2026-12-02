# ADR-003: PostgreSQL/PostGIS Data Access, Alembic Isolation, and Transaction-Local RLS under `tp_app`

| Attribute | Value |
| --- | --- |
| Date / Version | `2026-12-01` / `v1.0` |
| Status | **Accepted (R1 / Sprint 0 baseline)** — subject to R2 group/Ghost/Public Share expansion under `AUTH-02` |
| Owners | Backend + Technical Architect |
| Spikes / Evidence | `AUTH-01`, `DATA-01` — [AUTH-01 & DATA-01 Evidence Report](../spikes/auth-01-data-01-evidence.md) |
| Related | `FND-04`, `FND-05`, `FND-06`, `FND-07`, `ARCH-01`, `SYNC-01`, `AUTH-02` |

## 1. Context and Decision Drivers

TravelPartner stores private user data (accounts, trips, bookings, Vault metadata, expenses) in PostgreSQL 17 with PostGIS 3.5, served by an asynchronous CPython 3.14 (`standard GIL`) FastAPI monolith using SQLAlchemy 2.x async, `psycopg` 3, and bounded connection pools.

Key architectural drivers:

- **Prevent IDOR and API/DB authorization drift (`ASR-08`, `ASR-09`, `R-07`)**: Application-layer ownership checks alone can be defeated by a single missing `WHERE owner_account_id = ...` clause.
- **No elevated runtime DB role**: Runtime API and worker processes must connect exclusively as least-privilege `tp_app` (`NOSUPERUSER`, `NOBYPASSRLS`, non-owner, no DDL), completely isolated from `tp_migrator` (table owner, migrations only).
- **Zero pooled-connection context bleed**: Async SQLAlchemy connection pools reuse physical PostgreSQL sessions across requests, rollbacks, exceptions, and `asyncio.Task` cancellations. Any actor context bound to a session must never survive past transaction end.
- **No `SECURITY DEFINER` bypass for account lookup**: Authenticating a Bearer JWT yields `(issuer, subject)`, which must resolve to an internal `account_id` without granting `tp_app` unrestricted `SELECT` across all user accounts.
- **Maintainable migrations and PostGIS compatibility on CPython 3.14**: Alembic must cleanly manage relational constraints, RLS DDL, and PostGIS `geometry(Point, 4326)` columns without PostGIS extension noise or unnecessary third-party dependency risk.

## 2. Options Considered

| Option | Summary | Assessment / Verdict |
| --- | --- | --- |
| **A. Application-only filtering (no PostgreSQL RLS)** | Rely solely on FastAPI `Authorizer` and repository `WHERE owner_account_id = ...`. | **Rejected.** One forgotten filter exposes cross-account private rows; fails `ASR-09` defense-in-depth requirement. |
| **B. PostgreSQL RLS with session-level `SET` (`is_local=false`)** | Bind `app.account_id` at connection checkout and manually `RESET` on checkin. | **Rejected.** Pool checkout/checkin errors, driver resets, or cancelled tasks can leave stale actor GUCs on reused physical connections, causing catastrophic cross-account bleed. |
| **C. Direct client/mobile database writes or Supabase service-role runtime** | Let clients query tables directly or run API under a `BYPASSRLS` / table-owner role. | **Rejected.** Violates API command boundary, breaks transactional idempotency/audit invariants, and neutralizes PostgreSQL RLS. |
| **D. Two-layer API `Authorizer` + fail-closed PostgreSQL RLS under `tp_app` with transaction-local `set_config(..., true)` (Chosen)** | Enforce deny-by-default ownership in API `Authorizer` AND bind validated `DbActorContext` GUCs strictly transaction-locally inside `SqlAlchemyUnitOfWork` under non-owner `tp_app`. | **Selected.** Proven fail-closed across single-connection reuse, rollbacks, task cancellations, and 18 concurrent async tasks with zero `SECURITY DEFINER` bypasses. |

## 3. Decision

### 3.1. PostgreSQL Role Separation and RLS Ownership Model

1. **`tp_migrator` owns all application tables** and is the sole role allowed to execute Alembic DDL (`CREATE`/`ALTER`/`DROP`, `ENABLE ROW LEVEL SECURITY`, `CREATE POLICY`). `tp_migrator` credentials are never provided to API or worker processes.
2. **`tp_app` (`NOSUPERUSER`, `NOBYPASSRLS`, `NOCREATEDB`, `NOCREATEROLE`, non-owner)** is the sole runtime credential for API and worker processes. Because `tp_app` is not the table owner and lacks `BYPASSRLS`, PostgreSQL enforces `ENABLE ROW LEVEL SECURITY` on every query executed by `tp_app`.
3. Every migration creating a user-owned table MUST:
   - Execute `REVOKE ALL ON TABLE public.<table> FROM PUBLIC, tp_app;` before issuing minimal `GRANT`s.
   - Enable `ALTER TABLE public.<table> ENABLE ROW LEVEL SECURITY;`.
   - Define explicit fail-closed policies scoped `TO tp_app` using `NULLIF(current_setting('app.account_id', true), '')::uuid` (evaluating to `NULL` / falsy whenever unset or empty).
4. `FORCE ROW LEVEL SECURITY` is intentionally **not** required on `tp_migrator`-owned tables because `tp_migrator` is strictly isolated to release migrations; automated integration tests verify `tableowner = 'tp_migrator'`, `relrowsecurity = true`, and `tp_app` privilege-escalation denial (`DISABLE ROW LEVEL SECURITY`, `DROP POLICY`, `SET ROLE tp_migrator`).

### 3.2. Transaction-Local Actor Context Contract (`DbActorContext`)

1. All runtime transactions binding user context MUST use `DbActorContext` and `SqlAlchemyUnitOfWork` (`backend/src/travel_partner/platform/uow.py`).
2. `bind_db_actor_context(session, actor_context)` enforces `session.in_transaction()` (failing closed if called outside a transaction) and binds four GUCs in one parameterized round-trip with literal `is_local = true`:
   - `app.actor_id` (`acct:<uuid>`, `ext:sha256:<hex>`, or `sys:<component>`)
   - `app.actor_type` (`account`, `external`, or `system`)
   - `app.account_id` (canonical UUID string for `account`; empty string `""` for `external` and `system`)
   - `app.external_identity_hash` (`ext:sha256:<hex>` for authenticated principals; `""` for `system`)
3. Because `is_local = true`, PostgreSQL atomically discards all four settings on `COMMIT`, `ROLLBACK`, unhandled exception, or cancelled task — guaranteeing zero state leakage when the connection returns to the pool.
4. `DbActorContext.system(component)` intentionally leaves `app.account_id` and `app.external_identity_hash` empty so background/system actors fail closed on private user tables unless an explicit, audited operational role/policy is designed later.

### 3.3. Self-Only Account Resolution Without `SECURITY DEFINER`

Authenticated HTTP requests resolve `(issuer, subject)` to an internal `account_id` inside the request's `SqlAlchemyUnitOfWork` without elevated DB privileges:

1. Verify Bearer JWT via `JwksTokenVerifier` -> `Principal(issuer, subject, scopes)`.
2. Call `await uow.bind_actor_context(DbActorContext.from_principal(principal))` (binds `app.external_identity_hash = ext:sha256:<hex>`, `app.account_id = ""`).
3. Query `accounts` under a self-only RLS policy (`external_identity_hash = NULLIF(current_setting('app.external_identity_hash', true), '') OR id = NULLIF(current_setting('app.account_id', true), '')::uuid`).
4. Elevate the same transaction via `await uow.bind_actor_context(DbActorContext.from_principal(mapped_principal))` with the resolved `internal_account_id` before executing domain authorization and private-resource queries.

### 3.4. Two-Layer API Authorization and Concealment

- `DenyByDefaultAuthorizer` remains the runtime default in `create_app(...)`.
- Feature modules provide explicit deny-by-default policy authorizers implementing `Authorizer` (`core/auth.py`), checking `(action, resource_type, owner_account_id)` via `AuthorizationRequest`.
- Request DTOs use strict `ConfigDict(extra="forbid")` so client-supplied `owner_account_id`, `owner_id`, or `role` fields are rejected with `422 VALIDATION_ERROR`.
- Unmapped external identities and unregistered actions return `403 FORBIDDEN`. Cross-account probes on private resource IDs fail closed (`404 NOT_FOUND` via RLS concealment or `403 FORBIDDEN` via explicit authorizer) without leaking private payloads or confirming resource existence.

### 3.5. SQLAlchemy Async, Repository Boundary, Alembic, and PostGIS Spatial Strategy

- **Unit of Work & Repositories**: Each concurrent task receives an independent `AsyncSession` via `SqlAlchemyUnitOfWork` (never shared across `asyncio.gather`). Repositories call `flush()` only and never `commit()`. Domain mutations, `AuditWriter`, `Idempotency`, and `OutboxWriter` commit atomically in one UoW.
- **Constraints & Optimistic Concurrency**: Database constraints (`UNIQUE`, `FOREIGN KEY ... ON DELETE RESTRICT`, `CHECK` for visibility/non-empty strings/version/WGS-84 bounds) guard structural invariants alongside domain rules; concurrent updates use `WHERE id = :id AND owner_account_id = :owner AND version = :expected_version`, mapping zero-row updates to `409 VERSION_CONFLICT`.
- **Alembic & PostGIS on CPython 3.14**: `build_alembic_include_filters` + `load_extension_owned_relations` (`pg_depend`) excludes PostGIS system tables cleanly while preserving ordinary `public` tables. For `geometry(Point, 4326)` columns, a thin custom SQLAlchemy `UserDefinedType` using structural binary EWKB (`ST_GeomFromEWKB` on bind, `ST_AsEWKB(col, type_=self)` on column select, verifying the 2D Point + SRID `4326` header and finite IEEE-754 `float64` coordinates) paired with an Alembic `compare_type` guard for reflected `NullType` works cleanly on CPython 3.14 without adding `GeoAlchemy2` immediately — avoiding text EWKT scientific-notation parsing fragility (e.g., PostGIS 3.5 emits `SRID=4326;POINT(1e-10 10)` for near-zero values) and preserving lossless `float64` precision. Re-evaluate `GeoAlchemy2` in `R1.1` (`ROUTE-01` / `MAP-01`) only if multi-geometry types or complex GiST spatial queries justify the additional dependency.

## 4. Consequences

### Positive

- Closes `R-07` for R1 private single-owner resources: even a buggy SQL query omitting `WHERE owner_account_id = ...` returns zero cross-account rows and rejects cross-account writes at the PostgreSQL layer.
- Zero `SECURITY DEFINER` functions or elevated service roles required on the API hot path.
- Zero new runtime third-party Python dependencies added to `backend/uv.lock`.

### Trade-offs and Operational Obligations

- **Alembic autogenerate does not diff PostgreSQL RLS policies**: Every migration adding or modifying a domain table MUST include explicit RLS SQL and automated positive/negative `tp_app` RLS tests (including unset-context and cross-account bypass checks).
- **Mandatory context binding discipline**: Any endpoint or background job reading an RLS-protected table without binding a valid `DbActorContext` will observe 0 rows / write failures (safe fail-closed, but developers must wire `DbActorContext` consistently through `SqlAlchemyUnitOfWork`).
- **R2 group access complexity**: Multi-member trips (`Editor`/`Member`/`Ghost`/`Selected` scope) cannot rely on a simple single-column `owner_account_id = app.account_id` policy; `AUTH-02` must design indexed membership-backed RLS policies and benchmark query plans before R2.

## 5. Evidence and Prototype Disposition

Verified on **`2026-12-01`–`2026-12-02`** against real PostgreSQL 17 / PostGIS 3.5 (`travel_partner_test`, leaving shared `travel_partner` dev DB untouched) — full reproducible details in [AUTH-01 & DATA-01 Evidence Report](../spikes/auth-01-data-01-evidence.md) (`7f64694` + near-zero EWKB/EWKT fix):

- **180** backend fast tests + **27** PostgreSQL/PostGIS integration tests (**5** new `AUTH-01`/`DATA-01` proof tests + **22** foundation DB tests) passed.
- Proved 7 consecutive transactions on a `pool_size=1, max_overflow=0` pool (identical `pg_backend_pid()`) across commit, rollback, exception, and task cancellation had zero GUC bleed, and 18 concurrent `asyncio.gather` tasks on `pool_size=2` stayed 100% isolated.

| Artifact | Location | Disposition | Rationale |
| --- | --- | --- | --- |
| `DbActorContext`, `bind_db_actor_context`, `SqlAlchemyUnitOfWork(..., actor_context=...)` | `backend/src/travel_partner/platform/uow.py`, `backend/src/travel_partner/core/auth.py`, `backend/tests/unit/test_db_actor_context.py` | **Promoted to production platform** | Domain-agnostic, fully typed, unit- and DB-verified reusable primitive with zero production schema or OpenAPI impact. |
| Two-account & private-resource spike (`spike_accounts`, `spike_private_resources`, spike Alembic migration, spike repository, spike router, spike test suite) | `backend/tests/integration/spike_auth_data_01/` | **Kept strictly test-isolated (disposable)** | Preserves reproducible `AUTH-01`/`DATA-01` regression proof without exposing prototype routes, production OpenAPI drift, or fake domain tables. Retire once real `R1.0` `accounts` and `trips` migrations and RLS matrices ship. |

## 6. Implications for `ARCH-01` and `SYNC-01`

### Implications for `ARCH-01` (Queued Next)

- Mobile clients authenticate via OIDC/JWKS Bearer JWTs and communicate exclusively with FastAPI command/query routes — never direct database credentials or service-role keys.
- `ARCH-01` prototype backend endpoints should reuse `SqlAlchemyUnitOfWork` + `DbActorContext` directly so the walking skeleton exercises real `tp_app` RLS from its first mobile-to-DB round-trip.
- Real JWT `iat` validation (`pyjwt`) checks system UTC time; device/host test tokens in `ARCH-01` must use current UTC timestamps within `TP_AUTH_CLOCK_SKEW_SECONDS` (default 30s).

### Implications for `SYNC-01`

- **Custom API command + outbox/change-feed path**: Fits `ADR-003` natively — both command uploads and pull change-feed queries execute inside `SqlAlchemyUnitOfWork` under `tp_app` + `DbActorContext`, enforcing identical ownership/RLS boundaries on mutations, cursors, and tombstones.
- **PowerSync evaluation constraint**: If PowerSync is evaluated in `SYNC-01`, note that PowerSync pull replication reads PostgreSQL via a replication/sync role and applies PowerSync Sync Rules rather than FastAPI `Authorizer` + `tp_app` RLS. `SYNC-01` MUST explicitly verify permission parity, immediate revocation/cache purge, and private-scope enforcement across both API writes and pull replication before recommending PowerSync (`ADR-004`).

## 7. Remaining Gaps and Rollback / Migration Path

- **Remaining gaps (outside `AUTH-01` / `DATA-01`)**:
  - Real `accounts` / `trips` / `documents` / `expenses` tables, RLS policies, and per-feature IDOR test matrices (implemented in `R1.0`+ slices).
  - Account lifecycle, session/device revocation registry, and remote logout (`R1.0` Account slice + `OFFSEC-01`).
  - R2 multi-member role/Ghost/Selected/Public Share policies (`AUTH-02`).
  - `GeoAlchemy2` evaluation if `R1.1` requires multi-geometry/GiST indexing beyond `Point, 4326`.
- **Rollback / migration path**:
  - Physical spatial columns use standard PostGIS `geometry(Point, 4326)` DDL, so adopting `GeoAlchemy2` later requires only swapping the Python ORM column type with zero database migration.
  - Adjusting RLS policies later is an online `CREATE OR REPLACE` / `ALTER POLICY` / `DROP POLICY` + `CREATE POLICY` inside a forward-only `tp_migrator` Alembic migration transaction.
