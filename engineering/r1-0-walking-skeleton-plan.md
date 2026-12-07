# R1.0 Walking Skeleton — Implementation Plan

| Attribute | Value |
| --- | --- |
| Milestone / Target | **`R1.0 Walking Skeleton`** (first end-to-end production business slice after `BASE-READY` and Gate A) |
| Document Status | **Approved (`v1.5`, `765da7a`) — `R1.0-B0`–`R1.0-B5` (`5d462b0`) Accepted; `R1.0-B6` Verification & Spike Retirement Complete (physical Android accepted `8d02d90`, 10/10 live Supabase Auth accepted `f8af89b`/`a73a918`, legacy spike retirement & concurrency ports verified `b76566a`/`4ceec22` — ready for final sign-off)** |
| Gate A Status | **CLOSED (`GATE-A-PASSED`)** — `R1.0-B0` completed on `2026-12-04`: amended `AC-AD-08` passed on physical Xiaomi Redmi Note 13 Pro+ 5G at the HyperOS OEM Display XXL ceiling (`font_scale = 1.45`, Pass 4 APK `9c015482...`, zero clipping across cold launch and live in-process Settings transitions `1.45 -> 1.0 -> 1.45`; native `200%` Fabric rendering explicitly tracked as a deferred hardware limitation), and `ADR-002`–`ADR-006` are `Accepted`. |
| Date / Version | `2026-12-04` / `v1.5` |
| Owners | Technical Architect / Tech Lead + Backend + Mobile + QA |
| Accepted Baselines | `BASE-READY` (`a384cc6`, [base-ready-evidence.md](base-ready-evidence.md)), [ADR-002 (Accepted)](adr/002-mobile-native-architecture-and-local-storage.md), [ADR-003 (Accepted)](adr/003-postgres-rls-and-data-access.md), [ADR-004 (Accepted)](adr/004-sync-protocol-and-offline-engine.md), [ADR-005 (Accepted)](adr/005-route-time-and-money-invariants.md), [ADR-006 (Accepted)](adr/006-offline-security-and-private-vault-storage.md) |
| Physical Closure Evidence | [Combined Physical Android Closure Evidence](spikes/android-physical-closure-evidence.md) |

> [!IMPORTANT]
> **Strict Gate Discipline & `v1.1`–`v1.5` Revisions**:
> 1. **`R1.0-B0` / Gate A is CLOSED (`GATE-A-PASSED`)**: Physical Android verification passed on the Redmi Note 13 Pro+ 5G (`2026-12-04`, Pass 4 APK `9c015482...`) under the formalized OEM-maximum `AC-AD-08` amendment (`145%` HyperOS Display Text Size XXL ceiling; see Section 9 for the explicit deferred native `200%` Fabric limitation), and `ADR-002`, `ADR-004`, `ADR-005`, `ADR-006` are `Accepted`.
> 2. **Zero production R1.0 feature code** (`backend/src/travel_partner/modules/`, `backend/migrations/`, `contracts/openapi.json`, `apps/mobile/src/`, `apps/mobile/app/`, `apps/mobile/app.json`, lockfiles) starts until technical review approves this `v1.5` plan.
> 3. **Key security, authentication, and Android Fabric revisions (`v1.1`–`v1.5`)**:
>    - **Closed P1 #1 (cross-account membership self-grant)**: Replaced independent `trip_memberships` foreign keys with composite `FOREIGN KEY (trip_id, scope_id, account_id) REFERENCES public.trips (id, scope_id, owner_account_id)`, single-owner `UNIQUE (trip_id)`, a strictly acyclic PostgreSQL 17 RLS DAG (`sync_changes -> trips -> trip_memberships -> ∅`, preventing `42P17` policy recursion), direct owner-bound `trips` `SELECT` RLS (compatible with `INSERT ... RETURNING`), and terminal `REVOKED` `UPDATE` RLS preventing self-reactivation.
>    - **Closed P1 #2 (bypassable per-device revocation)**: Removed all security reliance on optional/client-controlled `X-Device-ID`. Every R1.0 domain route requires a cryptographically signed JWT session claim (`session_id` / `sid`) + `iat` verified by `JwksTokenVerifier`, matched against server-side `account_sessions(account_id, external_session_id_hash)` inside `SqlAlchemyUnitOfWork` (fail-closed on revoked or unregistered sessions).
>    - **Closed P2 (`v1.2` — Supabase Auth integration specified in `Section 2.5` & `Section 8`)**: Explicitly selected **ordinary first-party Supabase Auth (GoTrue REST API + Asymmetric JWT Signing Keys / JWKS)** with native mobile email/password sign-up, sign-in, and password recovery — explicitly **excluding** Supabase's separate OAuth 2.1 Server — and assigned its configuration, native UI, local GoTrue parity stub, and live staging verification across `R1.0-B1`–`R1.0-B6`.
>    - **Closed P2 (`v1.4`–`v1.5` — Crash-Safe Global-Logout Lock & Revocation Resolution)**: When Supabase Auth terminally rejects a refresh token (`400`/`401`/`403`, e.g., after `logout?scope=global` revokes Device 2's refresh token while its `access_token` is expired), Device 2 **FIRST atomically persists `auth_lock_marker.json` (`tmp -> moveAsync`) BEFORE deleting any token or starting async cleanup**, then locks protected local data (`VAULT_LOCKED`, SQLCipher closed, keys zeroized) and resolves revocation via `POST /api/v1/account/session-status` (`401 SESSION_REVOKED` -> immediate full cryptographic wipe; `200 EXPIRED_NOT_REVOKED` -> stay locked until fresh sign-in verifies `(account_id, session_epoch)`). `runFailClosedBootstrap()` enforces `recoverPendingWipes()` first and `auth_lock_marker.json` second — **before** opening SQLCipher or allowing ordinary offline-expiry reads (failing closed even on a corrupt marker or mid-transition force-stop).
>    - **Closed P2 (`v1.4` — Gate A Font-Scale Alignment & RN 0.76 Fabric Hardware Fix)**: Formalized `AC-AD-08` OEM-maximum (`145%`) hardware acceptance with native `200%` Android Fabric rendering explicitly documented as an unverified hardware limitation (host Jest/RNTL tests verify mocked layout/style invariants only, not native Fabric rendering), and carried Pass 4's `MainActivity.kt` `DisplayMetricsHolder.initDisplayMetrics(this)` + `ReactHost.reload("System fontScale changed")` hook into `R1.0-B3`'s `withAndroidSecurityHardening.cjs`.
> 4. **Product-owner accessibility scope (`2026-12-03` & `2026-12-04`)**: TalkBack screen-reader verification was explicitly removed from `AC-AD-08` and mobile app requirements; English UI copy (`i18n/en.ts`), non-color-only status indicators, and dynamic font scaling (without clipping across cold launches and live Settings transitions up to OEM max / `200%`) remain mandatory.

---

## 1. Scope, Acceptance Criteria, and Definition of Ready

### 1.1. End-to-End Scope (`R1.0 Walking Skeleton`)

Deliver the smallest production-grade, local-first vertical journey for a **Solo traveler** built directly on top of `BASE-READY` primitives and the accepted Gate A spike contracts:

```mermaid
flowchart LR
  S[1. Sign In\nFirst-Party Supabase Auth\nGoTrue + Signed JWT session_id/iat] --> A[2. Internal Account & Session Resolution\nPOST /api/v1/account/bootstrap\nfail-closed tp_app RLS]
  A --> C[3. Create / Read Solo Trip\nLocal SQLCipher + pending_operations\nor Server Sync Command]
  C --> P[4. Server & Local Persistence\nPostgreSQL 17 RLS + Audit + Idempotency\nSQLCipher + Keystore 3-Tier Keys]
  P --> Y[5. Sync Convergence\nPOST /api/v1/sync/commands\nGET /api/v1/sync/changes & snapshot]
  Y --> O[6. Offline Cold Read\nAirplane Mode + force-stop/reboot\n0 backend requests]
```

**Explicitly Out of Scope for `R1.0` (deferred to subsequent R1/R2 slices)**:
- `R1.1 Explore & Plan`: `CandidateRoute`, `CandidateMainStop`, `TripLeg`, `DayTripDestination`, `InterLegTransit`, two-phase `PreviewStructureChange -> ApplyStructureChange`, `Place` / `Wishlist`.
- `R1.2 Execute Solo`: `ScheduleItem`, `HardBooking`, `Checklist`, `Today View`, `Ripple Shift`, manual disruption recovery.
- `R1.3 Vault / Money / Reminder`: `DOC-01` private document upload/scan/quota pipeline, `Expense` / `Refund` / `FxRateSnapshot` ledger, three-view budget UI, local OS reminders, and background worker lifecycle auto-transitions (`JOB-01`).
- `R1.4 Offline Hardening`: full-dataset soak tests (30 legs, 90 days, 1,000 items), upgrade-from-previous-version migration tests, and backup/restore purge drills.
- `R2 / R3`: Multi-member group trips, `Editor`/`Member`/`Ghost Member` roles, invitations, ownership transfer, Public Share, Visa Export, Trip Clone, OCR extraction, and price tracking.
- TalkBack screen-reader verification (removed by explicit product-owner decision on `2026-12-03`).

### 1.2. Definition of Ready (`DoR`) Gate Checklist

Production coding for Batch `R1.0-B1` may begin **only when every item below is checked**:

- [x] **Gate A Closed (`R1.0-B0`)**: Physical Android font-scale verification passed on the Redmi Note 13 Pro+ 5G (Pass 4 APK `9c015482...`, amended `AC-AD-08: PASS` at HyperOS OEM max `145%` across cold launch and live in-process Settings transitions `1.45 -> 1.0 -> 1.45`, with native `200%` Fabric rendering explicitly tracked as a deferred hardware limitation in Section 9) and `ADR-002`, `ADR-004`, `ADR-005`, `ADR-006` are `Accepted` alongside `ADR-003`.
- [x] **Final `R1.0-B0` & `v1.5` Plan Sign-Off**: Technical review approved `v1.5` at `765da7a` with zero unresolved P0/P1/P2 findings, and `R1.0-B1` was accepted at `0d6f1ff` ([r1-0-walking-skeleton-evidence.md](r1-0-walking-skeleton-evidence.md#2-r10-b1-verification-evidence-0d6f1ff)).
- [x] **Requirement Traceability Bound**: Every `R1.0` batch traces to `BR-ACC01`, `BR-ACC02`, `BR-ACC03`, `AC-ACC01`, `AC-ACC02`, `AC-ACC03`, `BR-ST01`–`BR-ST10` (initial `EXPLORING` & non-`ACTIVE` soft-delete baseline), `ASR-01`, `ASR-02`, `ASR-06`, `ASR-07`, `ASR-09`, `ASR-13`, `ASR-15`, `NFR-05`–`NFR-12`, and `NFR-32`.
- [x] **UX States Specified in English**: Every screen defines `loading`, `empty`, `error`, `offline`, `pending sync`, `synced`, `conflict`, `sync failed`, `reauth_required`, `upgrade_required`, and `session_revoked` states using `apps/mobile/src/i18n/en.ts` (preserving Unicode user data).
- [x] **Authorization & Database-Boundary Security Frozen**: Composite ownership FK, non-recursive fail-closed `tp_app` RLS, signed-JWT trusted session revocation, and zero-PII log/error/audit allowlists are locked in Sections 2–4.
- [x] **Migration & Schema Compatibility Path Clear**: Forward/backward Alembic migrations (`0003`, `0004`), `schema_manifest.json` expand/contract updates, and rollback strategy are locked in Section 3.
- [x] **Dependencies Accounted For**: Expo SDK 52-compatible `expo-file-system` addition is isolated to `R1.0-B3` (existing `expo-linking` handles `travelpartner://auth/callback` recovery deep links; zero extra browser OAuth packages or backend Python runtime dependencies are needed in R1.0).

### 1.3. `R1.0 Walking Skeleton` Acceptance Criteria (`AC-R1.0-01`–`AC-R1.0-12`)

| ID | Criterion | Traceability | Verification Evidence |
| --- | --- | --- | --- |
| `AC-R1.0-01` | First-party Supabase Auth sign-up / sign-in / password recovery yields an asymmetric-signed Bearer JWT carrying `session_id` + `iat` (`ES256`/`RS256` verified via JWKS) that resolves to a stable internal `account_id`, registers an `ACTIVE` trusted `AccountSession` via idempotent `POST /api/v1/account/bootstrap`, and reads/updates profile (`display_name`, `preferred_currency`, `home_timezone`) via `GET`/`PATCH /api/v1/account` under fail-closed `tp_app` RLS without `SECURITY DEFINER`. | `BR-ACC01`, `BR-ACC02`, `AC-ACC01`, `AC-ACC02`, `ADR-003` | Backend API + PostgreSQL 17 RLS + mobile auth client + live staging Supabase Auth smoke |
| `AC-R1.0-02` | Authenticated Solo user creates a Trip (online or offline-first via client UUIDv4 + `trip.create` command) inheriting account `preferred_currency` default, preserving Unicode text, starting in `EXPLORING` (`mode = SOLO`, `version = 1`), with `owner_account_id` derived strictly server-side (client-supplied `owner_account_id`/`role`/`status` rejected `422`). | `BR-ACC01`, `BR-ST01`, `ASR-09`, `ASR-15` | Backend unit/API/DB + mobile tests |
| `AC-R1.0-03` | `GET /api/v1/trips` and `GET /api/v1/trips/{trip_id}` return strictly caller-owned non-deleted Solo Trips; cross-account probes fail closed (`404 NOT_FOUND` concealment via RLS + explicit `Authorizer`) AND direct `tp_app` SQL attempts to self-insert a `trip_memberships` row for another account's Trip/scope fail closed at the DB boundary (`23503` composite FK / `23505` single-owner unique / `42501` RLS for foreign `account_id`). | `ASR-09`, `R-07`, `ADR-003` | Two-account HTTP + `tp_app` RLS & anti-self-grant DB tests |
| `AC-R1.0-04` | Every sync command commits domain state (`trips`, `trip_memberships`), `sync_changes`, `entitlement_events` (on create/revoke), `audit_events`, and `COMPLETED` `idempotency_records` atomically inside one `SqlAlchemyUnitOfWork` under `tp_app` + `DbActorContext`. | `FND-06`, `FND-07`, `ADR-003`, `ADR-004` | Real PostgreSQL 17 transaction & rollback tests |
| `AC-R1.0-05` | `POST /api/v1/sync/commands` enforces `UNIQUE(actor_id, operation_id)` replay (`response_retention_days = 180`), `409 IDEMPOTENCY_MISMATCH`, `409 IDEMPOTENCY_IN_PROGRESS` (`Retry-After`), optimistic `base_version` (`409 VERSION_CONFLICT` with `server_snapshot`), 120-day cutoff (`409 SYNC_OPERATION_EXPIRED`), and `426 SYNC_PROTOCOL_UNSUPPORTED`. | `ADR-004`, `NFR-05`–`NFR-08` | Backend DB concurrency + API fault tests |
| `AC-R1.0-06` | `GET /api/v1/sync/changes` (`REPEATABLE READ, READ ONLY`, `commit_xid < pg_snapshot_xmin(pg_current_snapshot())`) never skips reversed concurrent commits, returns `410 SYNC_CURSOR_EXPIRED` with attached `entitlement_events`, and `GET /api/v1/sync/snapshot` verifies RFC 8785 JCS SHA-256 and preserves tombstones. | `ADR-004` | Reversed-commit DB concurrency + mobile resync tests |
| `AC-R1.0-07` | Mobile persists trips in per-account native SQLCipher (`PRAGMA cipher_version`, non-plaintext header) keyed by hardware-backed Android Keystore 3-tier hierarchy (`<= 512` B keys separate from Bearer/refresh tokens in `SecureTokenStore`), surviving `am force-stop` and cold device reboot without reprovisioning. | `ASR-01`, `NFR-11`, `ADR-002`, `ADR-006` | Mobile unit + physical Android cold-reboot check |
| `AC-R1.0-08` | Offline Solo Trip create -> force-stop cold restart (`Pending sync`) -> reconnect sync (`Synced`) -> offline cold restart read (`Synced`) completes with `0` backend requests during offline phases (Mode A & Mode B), preserving local drafts on `409` conflicts (`sync_conflicts`, zero silent LWW) and badge precedence `Conflict > Sync failed > Pending sync > Synced`. | `ASR-02`, `NFR-05`–`NFR-09`, `ADR-004` | Mobile SQLite fault suite + physical Android Mode A/B |
| `AC-R1.0-09` | Per-device revocation (`POST /api/v1/account/sessions/{session_id}/revoke`), current-session logout (`POST /api/v1/account/sessions/current/revoke`), and `revoke-all` bind strictly to the JWT's cryptographically signed `session_id`/`sid` + `iat` (impossible to bypass by omitting or spoofing any client header), returning `401 SESSION_REVOKED` (full cryptographic wipe). When Device 2 reconnects with an expired `access_token` after global logout (`logout?scope=global`) and Supabase Auth terminally rejects its `refresh_token`, Device 2 **atomically persists `auth_lock_marker.json` (`tmp -> moveAsync`) BEFORE deleting any token or running cleanup**, then locks protected local data (`VAULT_LOCKED`, SQLCipher closed, zero cached trips readable) and calls `POST /api/v1/account/session-status` (`401 SESSION_REVOKED` -> immediate full cryptographic wipe; `200 EXPIRED_NOT_REVOKED` -> stays locked until fresh sign-in verifies `(account_id, session_epoch)`). On every cold startup (`runFailClosedBootstrap()`), pending wipes run first and `auth_lock_marker.json` is enforced second (failing closed even on a corrupt marker or mid-transition force-stop) **before** opening SQLCipher or allowing ordinary offline-expiry reads. | `BR-ACC03`, `AC-ACC03`, `NFR-09`, `NFR-10`, `ADR-006` | Backend anti-bypass & `session-status` tests + mobile crash-interrupted lock/wipe-startup + physical Android force-stop/restart test |
| `AC-R1.0-10` | `contracts/openapi.json`, `contracts/generated/openapi.d.ts`, `schema_manifest.json`, `/health/ready`, and AST layer boundary rules (`core`/module `domain` & `application` zero FastAPI/SQLAlchemy imports) remain 100% synchronized. | `FND-01`, `FND-03B`, `FND-13` | `export_openapi.py --check`, `check:api-drift`, `test_layer_boundaries.py` |
| `AC-R1.0-11` | Production Android manifest enforces `allowBackup="false"`, `data_extraction_rules`, `FLAG_SECURE`, zero global cleartext; backend JSON logs, RFC 9457 errors, `audit_events`, and `adb logcat` contain `0` JWTs, refresh tokens, session IDs, or private notes. | `NFR-10`, `NFR-11`, `NFR-32`, `ADR-006` | Config-plugin test, redaction suites, device audit |
| `AC-R1.0-12` | All R1.0 mobile screens render English i18n copy (`i18n/en.ts`), non-color-only status badges, edge-to-edge safe areas, mocked `200%` layout/style invariants on `360dp`/`407dp`, and zero clipping on physical Android across cold launch and live Settings font-size transitions up to OEM maximum (`145%` on HyperOS) or `200%` on a `200%`-capable ROM. | `ASR-15`, `R-12`, `ADR-002` | Host RNTL layout-invariant tests + physical Android cold/live font-scale check (recording exact OS `font_scale`) |

---

## 2. Domain Model: Account & Solo Trip Fields, Lifecycle, Ownership, Authorization & Auth Decisions

### 2.1. Account & Trusted Authenticated Session Entities (`modules/accounts`)

#### `Account` (`public.accounts`)

| Field | Domain / Wire Type | Constraints & Defaults | Mutability & Rules |
| --- | --- | --- | --- |
| `id` | `UUID` | Server-generated UUIDv4 PK | Immutable internal canonical ID; stable across IdP claims updates. |
| `issuer` | `str` (`1..255`) | Non-blank; from verified JWT `iss` | Immutable; `UNIQUE(issuer, external_subject)`. |
| `external_subject` | `str` (`1..255`) | Non-blank; from verified JWT `sub` | Immutable; never accepted from request body. |
| `external_identity_hash` | `str` (`75`) | `ext:sha256:<64-hex>` via `derive_external_identity_hash(iss, sub)`; `UNIQUE` | Immutable; powers `tp_app` self-only RLS lookup before `internal_account_id` is resolved. |
| `display_name` | `str` (`1..120`) | Non-blank trimmed Unicode; default `"Traveler"` on initial bootstrap | User-editable via `PATCH /api/v1/account` (`BR-ACC01`, `BR-ACC02`). |
| `preferred_locale` | `str` (`2..16`) | Default `"en"`; R1 allowlist `{"en"}` | User-editable within supported locales; keeps i18n seam (`ASR-15`). |
| `preferred_currency` | `str` (`CHAR(3)`) | Uppercase ISO-4217 from `ADR-005` `iso4217-subset/v1`; default `"USD"` | User-editable; used as default `base_currency` for newly created Solo Trips (`AC-ACC01`). |
| `home_timezone` | `str` (`1..64`) | Strict canonical IANA key (`zoneinfo.available_timezones()`); rejects `"UTC+7"`, `"EST"`; default `"UTC"` | User-editable (`BR-ACC02`, `ADR-005`). |
| `status` | `AccountStatus` | `ACTIVE` \| `DELETION_PENDING` \| `DELETED`; default `ACTIVE` | Only `ACTIVE` accounts may mutate/sync trips. Non-`ACTIVE` fails closed (`403 FORBIDDEN`). Full 30-day deletion flow (`BR-ACC04`) wired in later R1 slice. |
| `deletion_requested_at` | `datetime \| None` | UTC `timestamptz`, nullable; `CHECK` non-null iff `status != 'ACTIVE'` | Server-managed only. |
| `session_epoch` | `int` (`>= 1`) | Default `1`, monotonically incremented on `revoke-all` | Server-managed only; exposed as non-sensitive integer to client profile. |
| `session_revoked_before_utc` | `datetime \| None` | UTC `timestamptz`, nullable; set to `clock.now()` on `revoke-all` | Server-managed only; any JWT with `int(iat) <= floor(session_revoked_before_utc)` fails closed with `401 SESSION_REVOKED` (closing same-second races). |
| `version` | `int` (`>= 1`) | Default `1`; incremented on every `PATCH /api/v1/account` | Optimistic concurrency token (`409 VERSION_CONFLICT`). |
| `created_at` / `updated_at` | `datetime` (UTC) | Server `Clock.now()` `timestamptz` | Server-managed only. |

#### `AccountSession` (`public.account_sessions`) — Trusted Authenticated Session Registry (`BR-ACC03`, `AC-ACC03`)

| Field | Type | Constraints & Defaults | Purpose & Security Binding |
| --- | --- | --- | --- |
| `id` | `UUID` | Server-generated UUIDv4 PK | Public target handle for `POST /api/v1/account/sessions/{session_id}/revoke`. |
| `account_id` | `UUID` | FK `accounts.id ON DELETE RESTRICT` | Strictly owner-bound via `tp_app` RLS. |
| `external_session_id_hash` | `str` (`75`) | `sid:sha256:<64-hex>` computed server-side from verified JWT `(issuer, session_id)`; `UNIQUE(account_id, external_session_id_hash)` | **Authoritative cryptographic binding** between a signed OIDC session and its server revocation state. Never accepted from client headers/body; hashed so raw IdP session tokens never appear in DB dumps or logs. |
| `device_id` | `str` (`1..128`) | `^[A-Za-z0-9._:-]{1,128}$` | **Non-security metadata only** (client installation ID recorded at bootstrap for UX correlation/audit; never used for authentication or revocation checks). |
| `device_label` | `str` (`1..120`) | Non-blank trimmed Unicode (e.g., `"Redmi Note 13 Pro+"`, `"Android Device"`) | **Non-security display label** shown in device list (`BR-ACC03`); never logged with PII. |
| `status` | `SessionStatus` | `ACTIVE` \| `REVOKED`; default `ACTIVE` | **Terminal once `REVOKED`**: any request carrying a JWT signed with this `session_id` (even after OIDC token refresh within the same IdP session, or if client omits/changes `device_id`) immediately receives **`401 SESSION_REVOKED`**. DB `UPDATE` RLS forbids `REVOKED -> ACTIVE`. |
| `last_seen_at` | `datetime` (UTC) | Updated opportunistically on bootstrap/sync (throttled >= 5 min to avoid write amplification) | Visibility for device management (`BR-ACC03`). |
| `revoked_at` | `datetime \| None` | Non-null iff `status = 'REVOKED'` | Audit & freshness proof. |
| `created_at` / `updated_at` | `datetime` (UTC) | Server `Clock.now()` | Server-managed only. |

### 2.2. Solo Trip & Membership Entities (`modules/trips`)

#### `Trip` (`public.trips`)

| Field | Domain / Wire Type | Constraints & Defaults | Mutability & R1.0 vs Later Rules |
| --- | --- | --- | --- |
| `id` | `UUID` | Client-generated UUIDv4 (offline-safe) or server-validated canonical UUID PK | Immutable after creation (`ADR-004`). |
| `owner_account_id` | `UUID` | FK `accounts.id ON DELETE RESTRICT` | Immutable in R1; **always derived server-side** from resolved `internal_account_id`. |
| `scope_id` | `str` (`max 96`) | Canonical `f"trip:{id}"`, `UNIQUE`; `CHECK (scope_id = ('trip:' || id::text))` | Immutable; links `trips`, `trip_memberships`, `sync_changes`, `entitlement_events`, and `ADR-006` `scope_dek` AAD. |
| `mode` | `TripMode` | `SOLO` (`CHECK (mode = 'SOLO')` in R1.0) | Immutable in R1; expands to `GROUP` in R2. |
| `status` | `TripStatus` | `EXPLORING` \| `PLANNING` \| `ACTIVE` \| `COMPLETED` \| `CANCELLED` \| `ARCHIVED` | R1.0 `trip.create` **always** initializes `EXPLORING` (`BR-ST01`); client cannot force arbitrary status via create/update. |
| `title` | `str` (`1..160`) | Non-blank trimmed Unicode (`btrim(title) <> ''`) | Editable via `trip.update` while non-deleted and not `COMPLETED`/`CANCELLED`/`ARCHIVED`. |
| `destination_summary` | `str` (`1..160`) | Non-blank trimmed Unicode (`btrim(destination_summary) <> ''`) | Editable via `trip.update`; lightweight R1.0 summary label before `R1.1` adds structured `CandidateMainStop`/`TripLeg` tables. |
| `notes` | `str` (`0..2000`) | Default `""`, Unicode preserved | Editable via `trip.update`; never echoed into logs or audit metadata. |
| `base_currency` | `str` (`CHAR(3)`) | Uppercase ISO-4217 from `iso4217-subset/v1`; defaults to `account.preferred_currency` if omitted on create | Editable in `EXPLORING` (locked once finalized/ledger entries exist in `R1.1`/`R1.3`). |
| `currency_registry_version` | `str` (`32`) | Default `"iso4217-subset/v1"` (`ADR-005`) | Server-enforced from active currency registry. |
| `expected_travelers` | `int` (`1..20`) | Default `1`, `CHECK (expected_travelers BETWEEN 1 AND 20)` | Budget-estimation assumption (`BR-01.6`); strictly never creates memberships. |
| `start_timezone` / `end_timezone` | `str \| None` (`1..64`) | Nullable in `EXPLORING`; strict canonical IANA key when present | Nullable in R1.0; required before `ACTIVE` in `R1.1` (`BR-ST01`, `AC-ST01`). |
| `start_at_utc` / `end_at_utc` | `datetime \| None` | Nullable UTC `timestamptz`; `CHECK (start_at_utc IS NULL OR end_at_utc IS NULL OR end_at_utc >= start_at_utc)` | Nullable in R1.0 `EXPLORING`; required before `ACTIVE` in `R1.1` (`FIXED_INSTANT` boundaries per `ADR-005`). |
| `version` | `int` (`>= 1`) | Default `1`; monotonically incremented on every `trip.update` / `trip.delete` | Optimistic concurrency guard (`409 VERSION_CONFLICT`). |
| `deleted_at` | `datetime \| None` | Nullable UTC `timestamptz` | Set by `trip.delete` (soft-delete tombstone for 30-day trash window `BR-ST07`); physical rows are never `DELETE`d by `tp_app`. |
| `created_at` / `updated_at` | `datetime` (UTC) | Server `Clock.now()` | Server-managed only. |

#### `TripMembership` (`public.trip_memberships`) — R1.0 Database-Enforced Single-Owner Entitlement Seam

| Field | Type | Constraints & Defaults | Purpose |
| --- | --- | --- | --- |
| `scope_id` | `str` (`max 96`) | Composite PK `(scope_id, account_id)` | Binds `entitlement_events` and sync scoping. |
| `account_id` | `UUID` | Composite PK `(scope_id, account_id)`, FK `accounts.id ON DELETE RESTRICT` | Strictly bound to `trips.owner_account_id` in R1.0 via composite FK. |
| `trip_id` | `UUID` | `NOT NULL`, **`UNIQUE (trip_id)`** (`uq_trip_memberships_trip_owner`), **composite FK `(trip_id, scope_id, account_id) REFERENCES public.trips (id, scope_id, owner_account_id) ON DELETE RESTRICT`** | Enforces at the database boundary that a Trip has **at most one** R1.0 owner membership and **only the true `trips.owner_account_id`** can ever hold a row for `(trip_id, scope_id)`. |
| `role` | `str` (`16`) | `OWNER` (`CHECK (role = 'OWNER')` in R1.0; expands to `EDITOR`/`MEMBER` in R2) | Consistent authorization model across R1 -> R2. |
| `status` | `str` (`16`) | `ACTIVE` \| `REVOKED`; default `ACTIVE` | Terminal once `REVOKED` under `tp_app` `UPDATE` RLS; revocation bumps `scope_version` + `key_epoch` and emits `entitlement_events`. |
| `scope_version` | `int` (`>= 1`) | Default `1` | Monotonic entitlement version (`ADR-004`). |
| `key_epoch` | `int` (`>= 1`) | Default `1` | Monotonic local encryption epoch (`ADR-006`). |
| `created_at` / `updated_at` | `datetime` (UTC) | Server `Clock.now()` | Server-managed only. |

### 2.3. Trip Lifecycle State Machine (`R1.0` Baseline vs `R1.1+` Expansion)

| State | Allowed in `R1.0`? | Semantics & Permitted Mutations | Transition Guard (`BR-ST01`–`BR-ST10`) |
| --- | --- | --- | --- |
| **`EXPLORING`** | **Yes (default on create)** | Initial state of every newly created Solo Trip. Owner can read, update `title`/`destination_summary`/`notes`/`base_currency`/`expected_travelers`, and soft-delete (`trip.delete`). | Created via `POST /api/v1/sync/commands` (`command_type = "trip.create"`). |
| **`PLANNING`** | Schema enum present; transitions in `R1.1` | Entered via `FinalizeCandidateRoute` or `StartPlanningFromKnownRoute` (`BR-ST01`). | Blocked from direct field mutation in `R1.0` (`status` is not client-writable). |
| **`ACTIVE`** | Schema enum present; transitions in `R1.1` | Active travel execution (`BR-ST02`); **soft-delete (`trip.delete`) is strictly forbidden while `ACTIVE`** (`BR-ST07`, enforced both in domain and `ck_trips_no_delete_while_active`). | Requires non-null `start_at_utc`/`end_at_utc` + IANA timezones (`AC-ST01`). |
| **`COMPLETED`** / **`CANCELLED`** | Schema enum present; transitions in `R1.1` | Terminal travel states (`BR-ST03`, `BR-ST05`, `BR-ST09`); never transition back to `PLANNING`/`ACTIVE`; soft-delete allowed. | Structural edits blocked; read-only in `R1.0`. |
| **`ARCHIVED`** | Schema enum present; transitions in `R1.1` | Read-only hidden archive of `COMPLETED`/`CANCELLED` (`BR-ST06`); soft-delete allowed. | Restores only to prior `COMPLETED`/`CANCELLED` state in `R1.1`. |
| **Soft-Deleted (`deleted_at IS NOT NULL`)** | **Yes (`trip.delete`)** | Excluded from active lists (`GET /api/v1/trips`), returns `404 NOT_FOUND` on direct read, propagates `change_type = 'TOMBSTONE'` in `sync_changes`, and rejects further `trip.update` with `409 VERSION_CONFLICT` (`server_snapshot` shows tombstone). | `BR-ST07` 30-day restore & purge job ship in later R1 slice; tombstones stay retained `>=` `sync_watermarks.min_retained_cursor` (`ADR-004`). |

### 2.4. Two-Layer Ownership & Authorization Matrix (`ADR-003` + `ADR-006`)

Every protected R1.0 endpoint executes **both**:
1. **Layer 1 — Trusted Session Verification + Composite FastAPI `Authorizer`**: `get_authenticated_account_session` resolves `(iss, sub)` + validates signed `session_id`/`sid` + `iat` against `accounts` and `account_sessions` inside `SqlAlchemyUnitOfWork`, elevates `DbActorContext`, and evaluates `R1PolicyAuthorizer` (`effective_scopes` + ownership; any unregistered `(action, resource_type)` fails closed `403 FORBIDDEN`).
2. **Layer 2 — PostgreSQL `tp_app` Fail-Closed RLS + Composite Ownership Constraints**: Transaction-local `set_config(..., true)` GUCs (`DbActorContext`) enforced directly by PostgreSQL 17.

| Action (`AuthorizationRequest.action`) | Resource Type | Required `effective_scopes` & Session State | Application Policy Check | PostgreSQL `tp_app` RLS / DB Boundary | Unauthorized / Cross-Account Behavior |
| --- | --- | --- | --- | --- | --- |
| `account.bootstrap` | `account` | `account:write`, signed `session_id` + `iat`, not globally revoked, session not `REVOKED` | Resolves/inserts caller's own `accounts` row + upserts `ACTIVE` `account_sessions` row by `external_session_id_hash` | `accounts` `SELECT`/`INSERT` matches `app.external_identity_hash`; `account_sessions` `INSERT` matches `app.account_id` & `status = 'ACTIVE'` | `401 UNAUTHENTICATED` (missing `session_id`/`iat`), `401 SESSION_REVOKED` (revoked session / `revoke-all`), `403 FORBIDDEN` (non-`ACTIVE` account or missing scope) |
| `account.read` | `account` | `account:read`, `ACTIVE` account + **`ACTIVE` registered `AccountSession`** | `owner_account_id == caller_account_id` | `accounts.id = app.account_id` | `401 SESSION_REVOKED`, `403 FORBIDDEN` (unbootstrapped session / non-`ACTIVE` account) |
| `account.update` | `account` | `account:write`, `ACTIVE` account + `ACTIVE` `AccountSession` | `owner_account_id == caller_account_id` + optimistic `expected_version` | `accounts` `UPDATE` matches `id = app.account_id` & immutable `external_identity_hash` | `401 SESSION_REVOKED`, `403 FORBIDDEN`, `409 VERSION_CONFLICT` |
| `account.sessions.list` / `revoke` | `account_session` | `account:read` (list) / `account:write` (revoke), `ACTIVE` account + `ACTIVE` `AccountSession` | `owner_account_id == caller_account_id` | `account_sessions.account_id = app.account_id`; `UPDATE` requires `status = 'ACTIVE'` | Non-owned `session_id` returns `404 NOT_FOUND` (concealment) |
| `account.session_status` *(read-only, zero-PII)* | `account_session` | Cryptographically verified JWKS signature + `iss` + `aud` + signed `session_id` + `iat` (`exp` tolerated strictly `<= 180d` past expiry on this route only; all other routes enforce strict `verify_exp=True`) | Evaluates global `session_revoked_before_utc`, `account_sessions.status`, and `account.status` with zero domain data or token minting | `accounts` + `account_sessions` self-only `SELECT` RLS (`external_identity_hash` -> `account_id`) | Invalid signature / expired `> 180d` -> `401 UNAUTHENTICATED`; revoked session / `revoke-all` / non-`ACTIVE` or unknown account -> **`401 SESSION_REVOKED`**; active expired session -> `200 { "session_status": "EXPIRED_NOT_REVOKED" }` |
| `trip.list` / `trip.read` | `trip` | `trips:read`, `ACTIVE` account + `ACTIVE` `AccountSession` | `owner_account_id == caller_account_id` + active `OWNER` membership | `trips` `SELECT`: `owner_account_id = app.account_id` AND `NOT EXISTS` revoked membership | Cross-account or deleted `trip_id` returns **`404 NOT_FOUND`** (zero existence oracle) |
| `sync.command.trip.create` | `trip` | `trips:write`, `ACTIVE` account + `ACTIVE` `AccountSession` | `owner_account_id == caller_account_id`; `extra="forbid"` rejects client `owner_account_id`/`role`/`status` (`422`) | `trips` `INSERT` enforces `owner_account_id = app.account_id AND mode = 'SOLO'`; subsequent `trip_memberships` `INSERT` enforces `account_id = app.account_id` RLS + composite FK `(trip_id, scope_id, account_id) -> trips(id, scope_id, owner_account_id)` + `UNIQUE(trip_id)` | `401 SESSION_REVOKED`, `403 FORBIDDEN`, `422 VALIDATION_ERROR` |
| `sync.command.trip.update` / `delete` | `trip` | `trips:write`, `ACTIVE` account + `ACTIVE` `AccountSession` | Re-checks session revocation + active `OWNER` membership **before** idempotency replay; `trip.delete` rejects `status = ACTIVE` (`409`) | `trips` `UPDATE` requires `owner_account_id = app.account_id` AND `EXISTS` matching `ACTIVE` `trip_memberships` row | Missing/non-owned `trip_id` -> `404 NOT_FOUND`; revoked scope -> `403 FORBIDDEN` |
| `sync.changes.read` / `sync.snapshot.read` | `sync_feed` | `trips:read`, `ACTIVE` account + `ACTIVE` `AccountSession` | Caller has `ACTIVE` account + `ACTIVE` `AccountSession` | `entitlement_events`: `target_account_id = app.account_id` (FK -> `trip_memberships`); `trips` & `sync_changes`: owner-bound + active membership | Revoked scopes emit `REVOKED` control event while returning `0` domain rows |

### 2.5. Frozen Authentication Decisions (Ordinary First-Party Supabase Auth, Session Binding, Refresh/Logout, and Scope Mapping)

All R1.0 authentication choices, configurations, UI ownership, and verification requirements are **frozen below** so Batch `R1.0-B1` has zero unresolved auth questions:

1. **Chosen Auth Integration — Ordinary First-Party Supabase Auth (GoTrue), Explicitly NOT Supabase OAuth 2.1 Server**:
   - **Why ordinary Supabase Auth (and NOT Supabase OAuth 2.1 Server)**: TravelPartner's mobile app is a **first-party application**, not a third-party OAuth client. Supabase's separate **OAuth 2.1 Server** turns Supabase into a third-party IdP and requires registering external OAuth clients plus building and hosting a separate web login/consent authorization UI (`authorization_path`), which is out of scope for R1 (no web app exists until R2 Public Share) and violates pet-project simplicity (`R-09`). `R1.0` therefore uses **ordinary first-party Supabase Auth (GoTrue REST API)** backed by **Supabase Asymmetric JWT Signing Keys (`ES256`/`RS256`)** exposed at `/auth/v1/.well-known/jwks.json`.
   - **Primary R1.0 Native Mobile Auth Flows (`BR-ACC01`, `AC-ACC01`, `AC-ACC02`)**: Implemented inside native Expo screens (`SignInScreen`, `SignUpScreen`, `RecoverPasswordScreen`, `ResetPasswordScreen`) calling a thin provider-neutral `AuthProviderClient` / `SupabaseAuthClient` (`apps/mobile/src/platform/auth/authClient.ts`) over HTTPS JSON REST (zero `@supabase/supabase-js` database client coupling, zero browser OAuth consent web app):
     - **Sign-Up**: `POST <AUTH_BASE_URL>/signup` (`{ email, password }`, optional `redirect_to: travelpartner://auth/callback`) -> returns session tokens or explicit email-confirmation-pending UI state when project confirmation is enabled.
     - **Sign-In**: `POST <AUTH_BASE_URL>/token?grant_type=password` (`{ email, password }`) -> returns `{ access_token, refresh_token, expires_in, expires_at, token_type, user }`.
     - **Password Recovery (`AC-ACC02`)**: `POST <AUTH_BASE_URL>/recover` (`{ email }`, `redirect_to: travelpartner://auth/callback`) -> user taps recovery email link opening `ResetPasswordScreen` via existing `expo-linking` -> `PUT <AUTH_BASE_URL>/user` (`{ password }` with the recovery session access token), preserving existing account & synced Trips.
     - **Silent Token Refresh**: `POST <AUTH_BASE_URL>/token?grant_type=refresh_token` (`{ refresh_token }`) -> returns rotated `{ access_token, refresh_token, expires_in, expires_at }`.
     - **IdP Logout (Refresh Token Revocation)**: `POST <AUTH_BASE_URL>/logout?scope=local` (current device) or `?scope=global` (revoke-all) with `Authorization: Bearer <access_token>`.
     - *(Future optional extension, outside R1.0 critical path)*: Outbound Social OAuth (Google/Apple via Supabase Auth `/auth/v1/authorize?provider=...` + `grant_type=pkce`) can be added later as another method on `AuthProviderClient` without changing FastAPI, `SecureTokenStore`, or `AccountSession`.
   - **Exact Configuration Matrix (Staging/Production vs Local Parity)**:

     | Layer | Setting / Setup Item | Staging / Production (Ordinary Supabase Auth) | Local Development (`dev_supabase_auth_stub.py`) |
     | --- | --- | --- | --- |
     | **Supabase Project Setup** | Asymmetric JWT Signing Keys & Redirects *(one-time env setup, verified in `R1.0-B6`)* | Enable **Asymmetric JWT Signing Key (`ES256` or `RS256`)** in Supabase Dashboard -> Settings -> JWT Keys (never legacy HS256); enable Email/Password provider; add `travelpartner://auth/callback` to Auth Redirect URLs. | Provided automatically by dev-only `backend/scripts/dev_supabase_auth_stub.py` (outside `backend/src/`, binding `127.0.0.1:8001`). |
     | **Mobile (`apps/mobile/src/bootstrap/config.ts`)** | `EXPO_PUBLIC_AUTH_BASE_URL` | `https://<project-ref>.supabase.co/auth/v1` (strict `https://` validated at startup) | `http://127.0.0.1:8001/auth/v1` (loopback HTTP allowed **only** when `EXPO_PUBLIC_ENVIRONMENT=local`; forwarded via `adb reverse tcp:8001 tcp:8001`) |
     | **Mobile** | `EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY` | Public Supabase publishable/`anon` key sent in `apikey` header strictly to `<AUTH_BASE_URL>` (**never** service-role key; **never** sent to FastAPI) | Local non-secret stub key (`local-dev-publishable-key`) |
     | **Mobile** | `EXPO_PUBLIC_AUTH_REDIRECT_URL` | `travelpartner://auth/callback` (handled by existing `expo-linking`) | `travelpartner://auth/callback` |
     | **Backend (`backend/src/travel_partner/bootstrap/config.py`)** | `TP_AUTH_ISSUER`, `TP_AUTH_AUDIENCE`, `TP_AUTH_JWKS_URL`, `TP_AUTH_ALGORITHMS`, `TP_AUTH_SESSION_ID_CLAIMS` | `https://<project-ref>.supabase.co/auth/v1`, `authenticated`, `https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json`, `["ES256", "RS256"]`, `["session_id", "sid"]` | `http://127.0.0.1:8001/auth/v1`, `authenticated`, `http://127.0.0.1:8001/auth/v1/.well-known/jwks.json`, `["ES256", "RS256"]`, `["session_id", "sid"]` |

   - **Strict Local <-> Production Parity & Zero FastAPI Password Handling**: `dev_supabase_auth_stub.py` implements the **exact same 6 GoTrue REST endpoints** (`/.well-known/jwks.json`, `/signup`, `/token?grant_type=password`, `/token?grant_type=refresh_token`, `/recover`, `/logout`) and mints ES256/RS256 JWTs with Supabase Auth's exact claim structure (`iss`, `sub`, `aud: "authenticated"`, `role: "authenticated"`, `session_id`, `iat`, `exp`). Mobile runs the **exact same `SupabaseAuthClient` and native screens**, and FastAPI runs the **exact same `JwksTokenVerifier`** (never receiving user passwords or Supabase `apikey` headers). Live Supabase Auth staging verification is explicitly assigned in `R1.0-B6` so local stub success is never confused with live cloud verification.
2. **Trusted Session Binding (Eliminating `X-Device-ID` Revocation Bypass)**:
   - `JwksTokenVerifier.verify(token)` extends `Principal` with optional backward-compatible fields `issued_at: datetime | None = None` (from numeric `iat`), `session_id: str | None = None` (from configured signed claim precedence `TP_AUTH_SESSION_ID_CLAIMS`, default `("session_id", "sid")` matching ordinary Supabase Auth's signed `session_id` UUID claim and portable to standard OIDC `sid`), and `token_role: str | None = None` (from optional `role` claim). Existing `GET /api/v1/me` and `FND-04` tests stay 100% intact.
   - Every R1.0 domain route executes `get_authenticated_account_session`:
     1. Rejects any JWT missing signed `session_id` or `issued_at` with **`401 UNAUTHENTICATED`**.
     2. Computes `external_session_id_hash = derive_external_session_hash(principal.issuer, principal.session_id)` (`sid:sha256:<64-hex>`).
     3. Inside `SqlAlchemyUnitOfWork` (first bound to `external_identity_hash`, then elevated to `account_id`), loads `accounts` and `account_sessions` by `(account_id, external_session_id_hash)`.
     4. Checks global revocation: if `account.session_revoked_before_utc` is set and `int(principal.issued_at.timestamp()) <= math.floor(account.session_revoked_before_utc.timestamp())` -> **`401 SESSION_REVOKED`** (closing same-second `revoke-all` races).
     5. Checks per-session revocation: if `account_sessions` row exists with `status == 'REVOKED'` -> **`401 SESSION_REVOKED`** on **every** endpoint including `POST /api/v1/account/bootstrap` (cannot self-reactivate a revoked session, cannot bypass by omitting/changing `device_id`, and cannot bypass by refreshing a JWT inside the same revoked Supabase Auth session!).
     6. On all non-bootstrap domain routes, if no `account_sessions` row exists for `external_session_id_hash` -> fails closed with **`403 FORBIDDEN`** (`code: "FORBIDDEN"`, detail indicating account bootstrap is required before accessing domain resources).
3. **Token Refresh, Offline Expiry, Protected-Data Lock, & Logout / Revocation Contract**:
   - **Proactive / Reactive Single-Flight Refresh**: Mobile stores `access_token` + `refresh_token` in `SecureTokenStore` (`WHEN_UNLOCKED_THIS_DEVICE_ONLY`). When online and `access_token` is within `60s` of `exp`, OR once upon receiving **`401 UNAUTHENTICATED`** (strictly **NEVER** on `401 SESSION_REVOKED`), a single-flight `refreshSessionToken()` calls `POST <AUTH_BASE_URL>/token?grant_type=refresh_token`, stores the rotated tokens, and retries the request once.
   - **Offline Expiry / Transient Refresh Error (IdP Unreachable)**: When the device is offline (`NETWORK_OFFLINE`, timeout, `5xx`) and cannot reach `<AUTH_BASE_URL>`, mobile keeps `sync_meta.auth_state = "REAUTH_REQUIRED"` (or `"OFFLINE"`), pauses sync, and **preserves** readable local encrypted SQLCipher data & pending Solo drafts so a traveler mid-flight whose 1-hour JWT expired retains offline access (`ADR-004` §3.2.6).
   - **Online Terminal Refresh Rejection (`400`/`401`/`403`, e.g., `invalid_grant`, `refresh_token_not_found`, `refresh_token_already_used`, `session_not_found` — Closing the Global-Logout Wipe Bypass)**:
     - Because Supabase Auth's global logout (`POST /logout?scope=global`) revokes all refresh tokens for the user without issuing a new access token, a reconnecting Device 2 whose `access_token` has already expired receives a terminal refresh rejection before any normal domain API call reaches FastAPI. Treating that rejection as readable offline expiry would leave cached trips readable on a revoked/lost device.
     - **Step 1 — Crash-Safe Write-Ahead Protected-Data Lock (`auth_lock_marker.json`, Strict Order)**:
       1. **Atomically persist the lock marker FIRST (before ANY token deletion or async cleanup)**: Write non-sensitive JSON `{ "state": "LOCKED_REAUTH_REQUIRED", "account_id": "<uuid>", "session_epoch": <int>, "locked_at_utc": "<iso>" }` (zero Trip/Account PII, zero tokens) to app-private `auth_lock_marker.json.tmp` and atomically rename via `moveAsync` -> `auth_lock_marker.json`. Only **after** this durable atomic rename succeeds may cleanup proceed.
       2. **Execute lock cleanup AFTER durable lock persistence**: Delete `refresh_token` from `SecureTokenStore`, zeroize in-memory `account_kek`/`dbkey`/`scope_dek` buffers, close SQLCipher (`db.closeAsync()`), clear TanStack Query cache, block all Trip/Vault UI reads (`VAULT_LOCKED`), and route immediately to the **Locked Re-Authentication Screen** (showing zero cached Trip/Account content).
       3. **Crash / Force-Stop Interruption & Corrupt-Marker Guarantee (`runFailClosedBootstrap()`)**: If the app is force-stopped or killed between (1) and (2) (leaving `refresh_token` or an expired `access_token` still in `SecureTokenStore`) or before Step 2 completes, the next offline or online cold launch checks `auth_lock_marker.json` **unconditionally before opening SQLCipher or evaluating ordinary offline-expiry readability**: any present (or malformed/corrupt!) `auth_lock_marker.json` keeps SQLCipher closed (`VAULT_LOCKED`), finishes idempotent `refresh_token` deletion, renders `LockedReauthScreen`, and resumes Step 2 once online. `auth_lock_marker.json` is deleted **only** after full wipe completes (`REMOTE_SESSION_REVOKED` / `LOGOUT` / `ACCOUNT_SWITCH`) or fresh online `POST /api/v1/account/bootstrap` confirms matching `(account_id, session_epoch)`.
     - **Step 2 — Immediate Server Revocation Resolution (`POST /api/v1/account/session-status`)**: While holding the still-signed (expired) `access_token` in `Authorization: Bearer <expired_jwt>`, Device 2 immediately calls FastAPI `POST /api/v1/account/session-status`. This dedicated read-only, zero-PII endpoint invokes `JwksTokenVerifier.verify(token, allow_expired_within_seconds=180 * 86400)` (strictly verifying `ES256`/`RS256` JWKS signature, `iss`, `aud`, signed `session_id`, and `iat`; every other route retains strict `verify_exp=True`) and evaluates `accounts` + `account_sessions` under `tp_app` RLS:
       - **`401 SESSION_REVOKED`** (returned if `account_sessions(S2).status == 'REVOKED'`, `int(iat) <= floor(account.session_revoked_before_utc)`, `account.status != 'ACTIVE'`, or account/session unknown): Device 2 **immediately deletes `access_token` and unconditionally executes `EncryptedAccountVault.wipeAccount("REMOTE_SESSION_REVOKED")`** — completing remote wipe immediately upon reconnect without requiring anyone to sign in!
       - **`200 { "session_status": "EXPIRED_NOT_REVOKED" }`** (returned strictly with zero PII only when the signed JWT maps to an `ACTIVE` account & `ACTIVE` session whose refresh token aged out naturally): Device 2 deletes the expired `access_token` and **stays fail-closed LOCKED** (`LOCKED_REAUTH_REQUIRED`), keeping the encrypted SQLCipher DB safely on disk (unreadable until the owner signs back in).
       - **Network error / `5xx` reaching `session-status`**: Device 2 **stays fail-closed LOCKED**, retains the expired `access_token` solely to retry `POST /api/v1/account/session-status` on next foreground/reconnect (deleted immediately on resolution, re-auth, or wipe), and never unlocks cached data.
     - **Step 3 — Post-Reauthentication Resolution (`POST /api/v1/account/bootstrap` from Locked Re-Auth Screen)**: When the user signs back in on the Locked Re-Auth screen (receiving fresh tokens), mobile compares `(returned.account_id, returned.session_epoch)` against `(locked_account_id, locked_session_epoch)`:
       - Different `account_id` -> executes `EncryptedAccountVault.wipeAccount("ACCOUNT_SWITCH")` on the prior locked account before unlocking the new account.
       - Same `account_id` and **`returned.session_epoch > locked_session_epoch`** (global `revoke-all` occurred while locked) -> executes `EncryptedAccountVault.wipeAccount("REMOTE_SESSION_REVOKED")` on the stale local DB/cache, then initializes a fresh encrypted SQLCipher DB and pulls clean server state (`GET /api/v1/sync/snapshot`).
       - Same `account_id` and `returned.session_epoch == locked_session_epoch` -> clears `LOCKED_REAUTH_REQUIRED`, unlocks the preserved encrypted SQLCipher DB, and runs `SyncCoordinator.syncOnce()` to push preserved offline Solo drafts.
       - An explicit **"Wipe Local Data & Sign Out"** escape button on the Locked Re-Auth screen unconditionally runs `EncryptedAccountVault.wipeAccount("LOGOUT")`.
   - **Current-Device Logout (`POST /api/v1/account/sessions/current/revoke`)**: Best-effort revokes the caller's own signed session in PostgreSQL (`status -> 'REVOKED'`) + best-effort calls `POST <AUTH_BASE_URL>/logout?scope=local` to invalidate the Supabase Auth refresh token, then **unconditionally** (even offline) runs `EncryptedAccountVault.wipeAccount("LOGOUT")` (cryptographic-erasure-first wipe journal -> destroy Keystore keys -> delete SQLCipher DB/WAL/SHM & vault dir -> clear `SecureTokenStore` & TanStack Query cache).
   - **Remote Device Revocation (`AC-ACC03`) & `revoke-all` (`AC-NFR-10`)**: Revoking session `S2` from Device 1 marks `account_sessions(S2).status = 'REVOKED'` in PostgreSQL (and `revoke-all` bumps `session_epoch`, sets `session_revoked_before_utc = now`, marks all `ACTIVE` sessions `REVOKED`, and calls `POST <AUTH_BASE_URL>/logout?scope=global` from the initiating client best-effort). When Device 2 reconnects: (a) if its `access_token` is still valid or refreshed, FastAPI returns **`401 SESSION_REVOKED`** on its first API call -> immediate full wipe; (b) if its `access_token` expired and global logout caused terminal refresh rejection, Step 1–2 above immediately locks protected data and resolves **`401 SESSION_REVOKED`** via `POST /api/v1/account/session-status` -> immediate full wipe.
4. **Deterministic JWT Scope Mapping Policy (Zero Environment Bypass Flags)**:
   - Implemented as a pure, unit-tested function `resolve_effective_scopes(principal: Principal) -> frozenset[str]` in `modules/accounts/domain/policies.py`:
     - **Rule 1 (Explicit fine-grained scopes win)**: Defined domain scope set `R1_DOMAIN_SCOPES = {"account:read", "account:write", "trips:read", "trips:write"}`. If `principal.scopes & R1_DOMAIN_SCOPES` is non-empty, return **strictly** `principal.scopes & R1_DOMAIN_SCOPES` (so a read-only token with `trips:read` is **always** denied `403` on writes, even if `openid` or `role="authenticated"` is also present).
     - **Rule 2 (Standard authenticated user baseline)**: Otherwise, if `principal.token_role == "authenticated"` (ordinary Supabase Auth user JWT) **or** `"openid"` in `principal.scopes` (portable standard OIDC user JWT), return `R1_DOMAIN_SCOPES`.
     - **Rule 3 (Fail closed)**: Otherwise (empty scopes, `anon` role, unrecognized machine token), return `frozenset()`, causing `R1PolicyAuthorizer` to deny every R1.0 domain route with **`403 FORBIDDEN`**.

---

## 3. Database Schema, Migrations, Constraints, Privileges, and RLS Policies

### 3.1. Alembic Migration Chain & Model Registration

Current production head is `20261025_0002` (`reliability_primitives`), recorded in `backend/src/travel_partner/platform/schema_manifest.json`. Business ORM models live strictly inside feature infrastructure packages (`modules/accounts/infrastructure/models.py`, `modules/trips/infrastructure/models.py`, `modules/sync/infrastructure/models.py`) and register onto `Base.metadata` via an explicit import list in `backend/migrations/env.py` — **never** by polluting `platform/models.py`.

| Revision (Planned) | Down Revision | Tables Created | `schema_manifest.json` Update |
| --- | --- | --- | --- |
| `0003_accounts_and_sessions` | `20261025_0002` | `public.accounts`, `public.account_sessions` | Update `compatible_revisions` + `minimum_revision` |
| `0004_solo_trips_and_sync` | `0003_accounts_and_sessions` | `public.trips`, `public.trip_memberships`, `public.sync_changes`, `public.entitlement_events`, `public.sync_watermarks` | Update `compatible_revisions` + `minimum_revision` |

Every migration MUST:
1. Execute exclusively under `tp_migrator` (`TP_DB_MIGRATOR_URL`); `tableowner = 'tp_migrator'` verified in integration tests.
2. Immediately execute `REVOKE ALL ON TABLE public.<table> FROM PUBLIC, tp_app;` (overriding `01-roles.sql` default privileges) before granting exact least-privilege operations to `tp_app`.
3. Enable `ALTER TABLE public.<table> ENABLE ROW LEVEL SECURITY;` on every user/scoped table and attach explicit fail-closed policies scoped `TO tp_app`.
4. Implement a clean `downgrade()` and pass the 2x idempotent Alembic verification (`upgrade -> downgrade -> upgrade`).

### 3.2. Physical DDL, Constraints, Privileges, and Fail-Closed RLS Policies

#### Migration `0003`: `public.accounts` and `public.account_sessions`

- **`public.accounts`**:
  - Columns: `id UUID PK`, `issuer VARCHAR(255) NOT NULL`, `external_subject VARCHAR(255) NOT NULL`, `external_identity_hash VARCHAR(75) NOT NULL`, `display_name VARCHAR(120) NOT NULL DEFAULT 'Traveler'`, `preferred_locale VARCHAR(16) NOT NULL DEFAULT 'en'`, `preferred_currency CHAR(3) NOT NULL DEFAULT 'USD'`, `home_timezone VARCHAR(64) NOT NULL DEFAULT 'UTC'`, `status VARCHAR(24) NOT NULL DEFAULT 'ACTIVE'`, `deletion_requested_at TIMESTAMPTZ NULL`, `session_epoch INTEGER NOT NULL DEFAULT 1`, `session_revoked_before_utc TIMESTAMPTZ NULL`, `version INTEGER NOT NULL DEFAULT 1`, `created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`, `updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`.
  - Constraints:
    - `uq_accounts_issuer_subject UNIQUE (issuer, external_subject)`
    - `uq_accounts_external_identity_hash UNIQUE (external_identity_hash)`
    - `ck_accounts_display_name_non_blank CHECK (btrim(display_name) <> '')`
    - `ck_accounts_currency_upper CHECK (preferred_currency ~ '^[A-Z]{3}$')`
    - `ck_accounts_status_valid CHECK (status IN ('ACTIVE', 'DELETION_PENDING', 'DELETED'))`
    - `ck_accounts_deletion_ts CHECK ((status = 'ACTIVE' AND deletion_requested_at IS NULL) OR (status <> 'ACTIVE' AND deletion_requested_at IS NOT NULL))`
    - `ck_accounts_epochs_positive CHECK (session_epoch >= 1 AND version >= 1)`
  - Grants to `tp_app`: `SELECT, INSERT, UPDATE` (**NO `DELETE`**).
  - RLS policies (`TO tp_app`):
    - `accounts_self_select (FOR SELECT)`: `external_identity_hash = NULLIF(current_setting('app.external_identity_hash', true), '') OR id = NULLIF(current_setting('app.account_id', true), '')::uuid`
    - `accounts_self_insert (FOR INSERT)`: `WITH CHECK (external_identity_hash = NULLIF(current_setting('app.external_identity_hash', true), '') AND status = 'ACTIVE')`
    - `accounts_self_update (FOR UPDATE)`: `USING (id = NULLIF(current_setting('app.account_id', true), '')::uuid) WITH CHECK (id = NULLIF(current_setting('app.account_id', true), '')::uuid AND external_identity_hash = NULLIF(current_setting('app.external_identity_hash', true), ''))`

- **`public.account_sessions`**:
  - Columns: `id UUID PK`, `account_id UUID NOT NULL REFERENCES public.accounts(id) ON DELETE RESTRICT`, `external_session_id_hash VARCHAR(75) NOT NULL`, `device_id VARCHAR(128) NOT NULL`, `device_label VARCHAR(120) NOT NULL`, `status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE'`, `last_seen_at TIMESTAMPTZ NOT NULL`, `revoked_at TIMESTAMPTZ NULL`, `created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`, `updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`.
  - Constraints & Indexes:
    - `uq_account_sessions_account_ext_sid UNIQUE (account_id, external_session_id_hash)`
    - `ck_account_sessions_sid_hash_format CHECK (external_session_id_hash ~ '^sid:sha256:[0-9a-f]{64}$')`
    - `ck_account_sessions_status CHECK (status IN ('ACTIVE', 'REVOKED'))`
    - `ck_account_sessions_revoked_ts CHECK ((status = 'ACTIVE' AND revoked_at IS NULL) OR (status = 'REVOKED' AND revoked_at IS NOT NULL))`
    - `ix_account_sessions_account_status (account_id, status)`
  - Grants to `tp_app`: `SELECT, INSERT, UPDATE` (**NO `DELETE`**).
  - RLS policies (`TO tp_app`):
    - `account_sessions_self_select (FOR SELECT)`: `account_id = NULLIF(current_setting('app.account_id', true), '')::uuid`
    - `account_sessions_self_insert (FOR INSERT)`: `WITH CHECK (account_id = NULLIF(current_setting('app.account_id', true), '')::uuid AND status = 'ACTIVE')`
    - `account_sessions_self_update (FOR UPDATE)`: `USING (account_id = NULLIF(current_setting('app.account_id', true), '')::uuid AND status = 'ACTIVE') WITH CHECK (account_id = NULLIF(current_setting('app.account_id', true), '')::uuid AND status IN ('ACTIVE', 'REVOKED'))` *(terminal `REVOKED`: once revoked, `tp_app` can never flip a session back to `ACTIVE`)*

#### Migration `0004`: `public.trips`, `public.trip_memberships`, `public.sync_changes`, `public.entitlement_events`, `public.sync_watermarks`

- **`public.trips`**:
  - Columns: `id UUID PK`, `owner_account_id UUID NOT NULL REFERENCES public.accounts(id) ON DELETE RESTRICT`, `scope_id VARCHAR(96) NOT NULL`, `mode VARCHAR(16) NOT NULL DEFAULT 'SOLO'`, `status VARCHAR(24) NOT NULL DEFAULT 'EXPLORING'`, `title VARCHAR(160) NOT NULL`, `destination_summary VARCHAR(160) NOT NULL`, `notes VARCHAR(2000) NOT NULL DEFAULT ''`, `base_currency CHAR(3) NOT NULL DEFAULT 'USD'`, `currency_registry_version VARCHAR(32) NOT NULL DEFAULT 'iso4217-subset/v1'`, `expected_travelers SMALLINT NOT NULL DEFAULT 1`, `start_timezone VARCHAR(64) NULL`, `end_timezone VARCHAR(64) NULL`, `start_at_utc TIMESTAMPTZ NULL`, `end_at_utc TIMESTAMPTZ NULL`, `version INTEGER NOT NULL DEFAULT 1`, `deleted_at TIMESTAMPTZ NULL`, `created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`, `updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`.
  - Constraints & Indexes:
    - `uq_trips_scope_id UNIQUE (scope_id)`
    - **`uq_trips_id_scope_owner UNIQUE (id, scope_id, owner_account_id)`** *(target for composite ownership FK on `trip_memberships`)*
    - `ck_trips_scope_format CHECK (scope_id = ('trip:' || id::text))`
    - `ck_trips_mode_r1 CHECK (mode = 'SOLO')`
    - `ck_trips_status_valid CHECK (status IN ('EXPLORING', 'PLANNING', 'ACTIVE', 'COMPLETED', 'CANCELLED', 'ARCHIVED'))`
    - `ck_trips_title_non_blank CHECK (btrim(title) <> '')`
    - `ck_trips_dest_non_blank CHECK (btrim(destination_summary) <> '')`
    - `ck_trips_currency_upper CHECK (base_currency ~ '^[A-Z]{3}$')`
    - `ck_trips_travelers_range CHECK (expected_travelers BETWEEN 1 AND 20)`
    - `ck_trips_boundary_order CHECK (start_at_utc IS NULL OR end_at_utc IS NULL OR end_at_utc >= start_at_utc)`
    - `ck_trips_version_positive CHECK (version >= 1)`
    - `ck_trips_no_delete_while_active CHECK (NOT (status = 'ACTIVE' AND deleted_at IS NOT NULL))`
    - Indexes: `ix_trips_owner_updated (owner_account_id, updated_at DESC, id)` (partial `WHERE deleted_at IS NULL`), `ix_trips_owner_all (owner_account_id)`.
  - Grants to `tp_app`: `SELECT, INSERT, UPDATE` (**NO `DELETE`** — explicit tombstones only per `ADR-004`).
  - RLS policies (`TO tp_app`):
    - **`trips_owner_select (FOR SELECT)`**:
      ```sql
      owner_account_id = NULLIF(current_setting('app.account_id', true), '')::uuid
      AND NOT EXISTS (
        SELECT 1 FROM public.trip_memberships m
        WHERE m.trip_id = trips.id
          AND m.scope_id = trips.scope_id
          AND m.account_id = trips.owner_account_id
          AND m.status = 'REVOKED'
      )
      ```
      *(Enforces direct ownership at the DB boundary, stays compatible with PostgreSQL 17 `INSERT INTO trips ... RETURNING` before the `trip_memberships` row is inserted in the same transaction, hides revoked scopes immediately, and prevents any rogue membership from ever unlocking another account's Trip.)*
    - **`trips_owner_insert (FOR INSERT)`**:
      ```sql
      WITH CHECK (
        owner_account_id = NULLIF(current_setting('app.account_id', true), '')::uuid
        AND mode = 'SOLO'
      )
      ```
    - **`trips_owner_update (FOR UPDATE)`**:
      ```sql
      USING (
        owner_account_id = NULLIF(current_setting('app.account_id', true), '')::uuid
        AND EXISTS (
          SELECT 1 FROM public.trip_memberships m
          WHERE m.trip_id = trips.id
            AND m.scope_id = trips.scope_id
            AND m.account_id = trips.owner_account_id
            AND m.status = 'ACTIVE'
        )
      )
      WITH CHECK (
        owner_account_id = NULLIF(current_setting('app.account_id', true), '')::uuid
        AND mode = 'SOLO'
        AND EXISTS (
          SELECT 1 FROM public.trip_memberships m
          WHERE m.trip_id = trips.id
            AND m.scope_id = trips.scope_id
            AND m.account_id = trips.owner_account_id
            AND m.status = 'ACTIVE'
        )
      )
      ```

- **`public.trip_memberships`** *(hardened against cross-account self-grant and self-reactivation)*:
  - Columns: `scope_id VARCHAR(96) NOT NULL`, `account_id UUID NOT NULL REFERENCES public.accounts(id) ON DELETE RESTRICT`, `trip_id UUID NOT NULL`, `role VARCHAR(16) NOT NULL DEFAULT 'OWNER'`, `status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE'`, `scope_version INTEGER NOT NULL DEFAULT 1`, `key_epoch INTEGER NOT NULL DEFAULT 1`, `created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`, `updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`.
  - Constraints & Indexes:
    - `pk_trip_memberships PRIMARY KEY (scope_id, account_id)`
    - **`uq_trip_memberships_trip_owner UNIQUE (trip_id)`** *(R1.0 Solo single-owner cardinality invariant)*
    - **`fk_trip_memberships_trip_owner FOREIGN KEY (trip_id, scope_id, account_id) REFERENCES public.trips (id, scope_id, owner_account_id) ON DELETE RESTRICT`** *(binds Trip, scope, and owner account atomically at the DB boundary — cross-account self-grant is structurally impossible!)*
    - `ck_trip_memberships_role CHECK (role = 'OWNER')`
    - `ck_trip_memberships_status CHECK (status IN ('ACTIVE', 'REVOKED'))`
    - `ck_trip_memberships_versions CHECK (scope_version >= 1 AND key_epoch >= 1)`
    - `ix_trip_memberships_account_status (account_id, status)`
  - Grants to `tp_app`: `SELECT, INSERT, UPDATE` (**NO `DELETE`**).
  - RLS policies (`TO tp_app` — strictly acyclic PostgreSQL 17 RLS DAG: `sync_changes -> trips -> trip_memberships -> ∅`, guaranteeing zero `42P17` plan-time policy recursion):
    - **`trip_memberships_self_select (FOR SELECT)`**:
      ```sql
      account_id = NULLIF(current_setting('app.account_id', true), '')::uuid
      ```
    - **`trip_memberships_owner_insert (FOR INSERT)`**:
      ```sql
      WITH CHECK (
        account_id = NULLIF(current_setting('app.account_id', true), '')::uuid
        AND role = 'OWNER'
        AND status = 'ACTIVE'
      )
      ```
      *(Intentionally omits a back-edge subquery into `trips` to keep the RLS dependency graph strictly acyclic and prevent PostgreSQL 17 `42P17` plan-time recursion because `trips` policies query `trip_memberships`. Cross-account self-grant is structurally impossible at the database boundary: inserting with `account_id = A` on Account B's `(trip_id, scope_id)` violates composite `fk_trip_memberships_trip_owner` (`23503`) and `uq_trip_memberships_trip_owner` (`23505`), while inserting with `account_id = B` violates `trip_memberships_owner_insert` RLS (`42501`), and `trips_owner_select` independently enforces `trips.owner_account_id = app.account_id`.)*
    - **`trip_memberships_owner_update (FOR UPDATE)`**:
      ```sql
      USING (
        account_id = NULLIF(current_setting('app.account_id', true), '')::uuid
        AND status = 'ACTIVE'
      )
      WITH CHECK (
        account_id = NULLIF(current_setting('app.account_id', true), '')::uuid
        AND role = 'OWNER'
        AND status IN ('ACTIVE', 'REVOKED')
      )
      ```
      *(Once a membership is `REVOKED`, `USING` evaluates false and `tp_app` can never self-reactivate it.)*

  > [!NOTE]
  > **R2 Multi-Member Evolution Path (`AUTH-02`)**: In R2, an `AUTH-02` migration will replace `uq_trip_memberships_trip_owner` with a partial unique index `UNIQUE (trip_id) WHERE role = 'OWNER' AND status = 'ACTIVE'`, replace `fk_trip_memberships_trip_owner` with `(trip_id, scope_id) REFERENCES trips(id, scope_id)`, and scope `trip_memberships` `INSERT`/`UPDATE` RLS so **only the existing `OWNER`** (never an uninvited account) can grant or revoke non-owner memberships (`EDITOR`/`MEMBER`). Keeping the strict 3-column composite FK in R1.0 prevents any cross-account self-grant during the entire R1 Solo release.

- **`public.sync_changes`** (append-only commit-safe `xid8` change feed — promoted from `ADR-004`):
  - Columns: `change_seq BIGINT GENERATED ALWAYS AS IDENTITY PK`, `commit_xid xid8 NOT NULL DEFAULT pg_current_xact_id()`, `scope_id VARCHAR(96) NOT NULL REFERENCES public.trips(scope_id) ON DELETE RESTRICT`, `entity_type VARCHAR(32) NOT NULL`, `entity_id UUID NOT NULL`, `change_type VARCHAR(16) NOT NULL`, `entity_version INTEGER NOT NULL`, `origin_operation_id VARCHAR(128) NOT NULL`, `payload_json JSONB NOT NULL`, `occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`.
  - Constraints & Indexes: `ck_sync_changes_entity_type CHECK (entity_type IN ('trip'))`, `ck_sync_changes_type CHECK (change_type IN ('UPSERT', 'TOMBSTONE'))`, `ck_sync_changes_version CHECK (entity_version >= 1)`, `ix_sync_changes_commit_seq (commit_xid, change_seq)`, `ix_sync_changes_scope_seq (scope_id, change_seq)`, `ix_sync_changes_origin_op (origin_operation_id)`.
  - Grants to `tp_app`: `SELECT, INSERT` (**NO `UPDATE`, NO `DELETE`**) + `USAGE, SELECT` on identity sequence.
  - RLS policies (`TO tp_app`): `SELECT` and `INSERT` require:
    ```sql
    EXISTS (
      SELECT 1
      FROM public.trips t
      JOIN public.trip_memberships m
        ON m.trip_id = t.id
       AND m.scope_id = t.scope_id
       AND m.account_id = t.owner_account_id
      WHERE t.scope_id = sync_changes.scope_id
        AND m.account_id = NULLIF(current_setting('app.account_id', true), '')::uuid
        AND m.status = 'ACTIVE'
    )
    ```

- **`public.entitlement_events`** (append-only non-sensitive control stream — promoted from `ADR-004`):
  - Columns: `control_seq BIGINT GENERATED ALWAYS AS IDENTITY PK`, `commit_xid xid8 NOT NULL DEFAULT pg_current_xact_id()`, `target_account_id UUID NOT NULL REFERENCES public.accounts(id) ON DELETE RESTRICT`, `scope_id VARCHAR(96) NOT NULL`, `scope_version INTEGER NOT NULL`, `key_epoch INTEGER NOT NULL`, `status VARCHAR(16) NOT NULL`, `occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`.
  - Constraints & Indexes:
    - **`fk_entitlement_events_membership FOREIGN KEY (scope_id, target_account_id) REFERENCES public.trip_memberships (scope_id, account_id) ON DELETE RESTRICT`** *(prevents emitting forged entitlement events for arbitrary scopes not owned by `target_account_id`)*
    - `ck_entitlement_events_status CHECK (status IN ('ACTIVE', 'REVOKED'))`
    - `ck_entitlement_events_versions CHECK (scope_version >= 1 AND key_epoch >= 1)`
    - `ix_entitlement_events_target_commit (target_account_id, commit_xid, control_seq)`
  - Grants to `tp_app`: `SELECT, INSERT` (**NO `UPDATE`, NO `DELETE`**) + `USAGE, SELECT` on identity sequence.
  - RLS policies (`TO tp_app`): `SELECT` and `INSERT` enforce `target_account_id = NULLIF(current_setting('app.account_id', true), '')::uuid` (remains readable even after `trip_memberships.status` transitions to `REVOKED`, carrying zero sensitive payload).

- **`public.sync_watermarks`** (server compaction horizon — promoted from `ADR-004`):
  - Columns: `id SMALLINT PK CHECK (id = 1)`, `min_retained_xid xid8 NOT NULL DEFAULT '0'::xid8`, `min_retained_seq BIGINT NOT NULL DEFAULT 0 CHECK (min_retained_seq >= 0)`, `updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`; seeded with `(1, '0'::xid8, 0, NOW())`.
  - Grants to `tp_app`: **`SELECT` ONLY** (**NO `INSERT`, `UPDATE`, `DELETE`**; advanced solely by privileged compaction maintenance under `tp_migrator`/dedicated ops role strictly below `pg_snapshot_xmin(pg_current_snapshot())`).

- **Foundation tables (`idempotency_records`, `audit_events`) alignment**:
  - `audit_events` already enforces `SELECT, INSERT` only for `tp_app` (`20261025_0002`); all R1.0 commands write allowlisted metadata (`ALLOWED_AUDIT_METADATA_KEYS`) inside the domain UoW with `actor_id = "acct:<uuid>"` and `actor_type = "account"`.
  - `idempotency_records` enforces `UNIQUE(actor_id, operation_id)` where `actor_id` is server-derived `acct:<uuid>` after account resolution, preserving existing `FND-06` DB integration tests while `IdempotencyService.execute(..., actor_context=DbActorContext.from_principal(mapped_principal))` guarantees transaction-local RLS context inside every command's `domain_uow`.

---

## 4. API Contracts, Validation, Errors, Idempotency, and Concurrency Behavior

### 4.1. OpenAPI 3.1.0 Endpoint Catalogue (`/api/v1/*`)

Existing foundation endpoints (`GET /health/live`, `GET /health/ready`, `GET /metrics`, `GET /api/v1/me`) remain 100% backward-compatible. All new R1.0 endpoints export deterministically into `contracts/openapi.json` and generate `contracts/generated/openapi.d.ts` via `pnpm run generate:api`.

| Method & Path | `operationId` | Purpose | Status Codes |
| --- | --- | --- | --- |
| `POST /api/v1/account/bootstrap` | `bootstrapAccount` | Idempotent sign-in account & trusted session resolution: looks up `(iss, sub)` or provisions `Account`, and registers/refreshes `AccountSession` keyed by the JWT's signed `session_id`/`sid` (accepting `device_id` and `device_label` in JSON body strictly as non-security display/audit metadata). Rejects already-revoked `session_id` with `401 SESSION_REVOKED`. | `200` (existing), `201` (created), `401`, `403`, `422`, `503` |
| `POST /api/v1/account/session-status` | `checkAccountSessionStatus` | Read-only, zero-PII revocation check for a locked client after terminal IdP refresh rejection (e.g., global logout while `access_token` expired). Verifies cryptographic JWKS signature + `iss` + `aud` + signed `session_id` + `iat` (tolerating `exp` up to `180d` past expiry strictly on this route) under `tp_app` RLS; returns `401 SESSION_REVOKED` if revoked/unknown/non-`ACTIVE`, or `200 { "session_status": "EXPIRED_NOT_REVOKED" }` if still `ACTIVE`. | `200`, `401`, `503` |
| `GET /api/v1/account` | `getCurrentAccount` | Read-only profile, `session_epoch`, and current `session_id` (internal UUID) for the authenticated account + `ACTIVE` session. | `200`, `401`, `403`, `503` |
| `PATCH /api/v1/account` | `updateCurrentAccount` | Update `display_name`, `preferred_currency`, `home_timezone`, `preferred_locale` with required `expected_version`. | `200`, `401`, `403`, `409`, `422`, `503` |
| `GET /api/v1/account/sessions` | `listAccountSessions` | List caller's registered sessions (`id`, `device_label`, `status`, `is_current`, `last_seen_at`, `revoked_at`) for `BR-ACC03`. Never exposes `external_session_id_hash`. | `200`, `401`, `403`, `503` |
| `POST /api/v1/account/sessions/current/revoke` | `revokeCurrentAccountSession` | Explicit current-device logout: revokes the caller's own signed session row (`ACTIVE -> REVOKED`) and emits `audit_events` (`LOGOUT`). | `200`, `401`, `403`, `503` |
| `POST /api/v1/account/sessions/{session_id}/revoke` | `revokeAccountSession` | Marks one owned session `REVOKED` (`AC-ACC03`); non-owned `session_id` returns `404 NOT_FOUND`. | `200`, `401`, `403`, `404`, `503` |
| `POST /api/v1/account/sessions/revoke-all` | `revokeAllAccountSessions` | Increments `session_epoch`, sets `session_revoked_before_utc = now`, marks all `ACTIVE` sessions `REVOKED`, emits `audit_events` (`AC-NFR-10`). | `200`, `401`, `403`, `503` |
| `GET /api/v1/trips` | `listTrips` | Cursor-paginated list of caller's active non-deleted Solo Trips (`limit: 1..100`, default `50`, `cursor` opaque). | `200`, `401`, `403`, `422`, `503` |
| `GET /api/v1/trips/{trip_id}` | `getTrip` | Read one owned active Solo Trip; non-owned or deleted returns `404 NOT_FOUND`. | `200`, `401`, `403`, `404`, `422`, `503` |
| `POST /api/v1/sync/commands` | `executeSyncCommand` | **Single authoritative write path (`ADR-004`)** for `trip.create`, `trip.update`, `trip.delete` (online and offline-queued). | `201` (create), `200` (update/delete/replay), `401`, `403`, `404`, `409`, `422`, `426`, `503` |
| `GET /api/v1/sync/changes` | `pullSyncChanges` | Commit-safe `xid8` incremental pull (`cursor`, `control_cursor`, `limit: 1..200`, `protocol_version`). | `200`, `401`, `403`, `410`, `422`, `426`, `503` |
| `GET /api/v1/sync/snapshot` | `getSyncSnapshot` | Consistent `REPEATABLE READ` full resync snapshot (`protocol_version`) with JCS SHA-256 checksum and minimal tombstones. | `200`, `401`, `403`, `422`, `426`, `503` |

> [!IMPORTANT]
> **Single Authoritative Write Path (`ADR-004`)**: `R1.0` intentionally does **not** expose a separate `POST /api/v1/trips` or `PATCH /api/v1/trips/{id}` write route alongside `POST /api/v1/sync/commands`. Every Solo Trip creation, edit, and soft-delete — whether triggered online or drained from the offline queue — flows through `POST /api/v1/sync/commands` so `UNIQUE(actor_id, operation_id)` idempotency, optimistic `base_version`, `sync_changes` publication, and `audit_events` can never diverge.

### 4.2. Validation & Strict Payload Rules

- **Strict DTO boundaries**: Every Pydantic request model uses `model_config = ConfigDict(extra="forbid")` (`owner_account_id`, `role`, `status`, `version`, `deleted_at`, `external_session_id_hash` rejected with `422 VALIDATION_ERROR`).
- **Strict JSON parsing**: `POST /api/v1/sync/commands`, `POST /api/v1/account/bootstrap`, and `PATCH /api/v1/account` validate raw bodies via `core/canonical_json.py:parse_strict_json_object` (rejecting duplicate JSON keys and `NaN`/`Infinity`).
- **Headers (Zero Client-Controlled Security Headers)**:
  - `Authorization: Bearer <jwt>` (required on all `/api/v1/*` routes; must carry cryptographically signed `session_id`/`sid` + `iat` on all R1.0 domain routes).
  - `X-Correlation-ID` (optional, validated `^[A-Za-z0-9._-]{1,64}$` by existing `RequestContextMiddleware`).
  - **No `X-Device-ID` authentication/revocation header**: `device_id` and `device_label` are passed strictly in JSON bodies (`POST /api/v1/account/bootstrap` and `POST /api/v1/sync/commands`) as non-security audit/UX metadata; omitting or altering them has zero effect on session validation or revocation.
- **Domain value validation**:
  - `title` / `destination_summary` / `display_name` / `device_label`: stripped non-empty length bounds, Unicode preserved intact without transliteration (`ASR-15`).
  - `base_currency` / `preferred_currency`: validated against `iso4217-subset/v1` registry (`ADR-005`).
  - `home_timezone` / `start_timezone` / `end_timezone`: validated via `zoneinfo.available_timezones()` (rejects fixed offsets like `"UTC+7"`).
  - `client_created_at`: strictly timezone-aware UTC ISO-8601 datetime (`ADR-005`).
  - `cursor` / `control_cursor`: strictly `^(0|[1-9][0-9]{0,19}):(0|[1-9][0-9]{0,19})$` bounded by `uint64` `xid` and `int64` `seq`.

### 4.3. RFC 9457 Error Contract & Platform Extensions

Extend `backend/src/travel_partner/core/errors.py` (`ErrorCode`, `AppError`) and `api/errors.py` (`_STATUS_BY_CODE`, `ProblemDetails`, `build_problem_response`) cleanly with structured, allowlisted RFC 9457 extension fields (never leaking secrets or raw user input):

| `ErrorCode` | HTTP Status | Extension Fields (Allowlisted) | Trigger & Client Action |
| --- | --- | --- | --- |
| `UNAUTHENTICATED` | `401` (`WWW-Authenticate`) | — | Missing/invalid/naturally expired JWT, or JWT lacking signed `session_id`/`iat` -> Mobile attempts single-flight silent refresh once; if re-auth needed, sets `REAUTH_REQUIRED` and **preserves** offline trips & pending drafts (`ADR-004`). |
| `SESSION_REVOKED` *(new)* | `401` (`WWW-Authenticate`) | `session_revoked: true` | Verified JWT `session_id` is `REVOKED` in `account_sessions` OR `int(iat) <= floor(account.session_revoked_before_utc)` -> Mobile skips refresh and executes **immediate full cryptographic wipe** (`ADR-006`). |
| `FORBIDDEN` | `403` | — | Unbootstrapped session, non-`ACTIVE` account, insufficient `effective_scopes`, or revoked trip scope. |
| `NOT_FOUND` | `404` | — | Missing or non-owned `trip_id` / `session_id` (RLS concealment). |
| `VERSION_CONFLICT` | `409` | `server_version`, `server_snapshot` | Stale `base_version` / `expected_version` or edit against tombstoned/active-delete-blocked Trip -> Mobile saves `sync_conflicts` (`Conflict`, zero silent LWW). |
| `IDEMPOTENCY_MISMATCH` | `409` | — | Same `(actor_id, operation_id)` with different command/version/canonical payload -> Mobile marks `FAILED_TERMINAL` (`Sync failed`). |
| `IDEMPOTENCY_IN_PROGRESS` | `409` (`Retry-After: 1`) | — | Concurrent duplicate command in flight -> Mobile retains `PENDING`, backs off per `Retry-After`, retries same `operation_id`. |
| `SYNC_OPERATION_EXPIRED` *(new)* | `409` | `max_offline_days: 120` | Unapplied new command older than 120 days -> Mobile marks `FAILED_TERMINAL`, preserves draft for user review/resubmit. |
| `SYNC_CURSOR_EXPIRED` *(new)* | `410` | `min_retained_cursor`, `resync_required: true`, `entitlement_events`, `next_control_cursor` | Client cursor `< sync_watermarks` -> Mobile processes attached `entitlement_events` FIRST, then runs `GET /api/v1/sync/snapshot`. |
| `VALIDATION_ERROR` | `422` | `errors: ValidationIssue[]` | Invalid schema, unknown fields (`extra="forbid"`), invalid currency/timezone/UUID. |
| `SYNC_PROTOCOL_UNSUPPORTED` *(new)* | `426` | `supported_versions: [1]` | Unsupported `sync_protocol_version` / `protocol_version` -> Mobile sets `UPGRADE_REQUIRED` and preserves pending drafts. |
| `AUTH_NOT_CONFIGURED` / `DEPENDENCY_UNAVAILABLE` | `503` | — | Auth disabled (`TP_AUTH_ENABLED=false`) or JWKS/DB unavailable. |

### 4.4. Idempotency & Concurrency Guarantees

1. **180-Day Idempotency Replay vs 120-Day Offline Cutoff (`ADR-004` §3.1)**:
   - `POST /api/v1/sync/commands` calls `IdempotencyService.execute(...)` with `actor_id = "acct:<internal_account_id>"`, `retention_days = 180`, and **`response_retention_days = 180`** (persisting only compact, non-sensitive sync ACK metadata validated by `validate_persisted_response_payload`).
   - Already-committed operations replayed within 180 days deduplicate cleanly (`replayed: true`, zero double mutation); **new** unapplied commands with `server_now - client_created_at > 120 days` abort inside the handler with `409 SYNC_OPERATION_EXPIRED` (releasing the `IN_PROGRESS` row).
   - Trusted session revocation AND authorization are always re-checked **before** returning a cached idempotent replay (`FND-06`).
2. **Race-Free Account Bootstrap & Row-Level Optimistic Concurrency**:
   - `POST /api/v1/account/bootstrap` uses PostgreSQL `INSERT ... ON CONFLICT (external_identity_hash) DO NOTHING` (for `accounts`) and `INSERT ... ON CONFLICT (account_id, external_session_id_hash) DO NOTHING` (for `account_sessions`) followed by `SELECT` + revocation-status check inside one `SqlAlchemyUnitOfWork`, making concurrent first-login requests idempotent without `500 IntegrityError`.
   - `trip.create` checks whether `entity_id` already exists (handling cross-operation duplicate UUID collisions deterministically with `409 VERSION_CONFLICT` + `server_snapshot` if owned by caller, or an opaque `409` with zero foreign snapshot on `IntegrityError` if another account owns that UUID).
   - `trip.update` and `trip.delete` lock the target row via `SELECT ... FROM trips WHERE id = :id FOR UPDATE` inside `SqlAlchemyUnitOfWork`, verifying `deleted_at IS NULL`, `status != 'ACTIVE'` (for `trip.delete`), and `trip.version == base_version`.
3. **Commit-Safe MVCC Publication (`xid8` Horizon)**:
   - `GET /api/v1/sync/changes` and `GET /api/v1/sync/snapshot` open `SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY`, bind `DbActorContext`, read `safe_xmin = pg_snapshot_xmin(pg_current_snapshot())`, and publish strictly rows where `commit_xid < safe_xmin`. Reversed concurrent commits never advance past an earlier uncommitted transaction.

---

## 5. Mobile Encrypted Persistence, Sync Commands, Retries, and Revocation

### 5.1. Hardware-Backed Key Hierarchy & Storage Seam (`ADR-002` + `ADR-006`)

```mermaid
flowchart TD
  SS["SecureTokenStore (expo-secure-store)\nWHEN_UNLOCKED_THIS_DEVICE_ONLY (<= 2048 B)\naccess_token + refresh_token + active_account_id + device_id"]
  KV["ExpoSecureStoreKeyVault (<= 512 B ceiling)\nCross-alias serialized setItemIfAbsent\nAndroid Keystore TEE / StrongBox"]
  KV --> RK["tp.offsec.v1.device_root_key (256-bit)"]
  RK -->|"AES-256-GCM AAD=wrap-kek|v1|<acct>"| KEK["account_kek (per account)"]
  KEK -->|"AES-256-GCM AAD=wrap-dbkey|v1|<acct>"| DBK["sqlcipher_db_key (64-hex)"]
  KEK -->|"AES-256-GCM AAD=wrap-dek|v1|<acct>|<scope>|<epoch>"| DEK["scope_dek (per trip scope & epoch)"]
  DBK --> DB["ExpoSqlCipherAdapter\ntp_acct_<accountHash>.db\nSingle keyed conn + FIFO opQueue\nBEGIN IMMEDIATE / SAVEPOINT"]
  DEK --> ENC["EncryptedAccountVault\ntp_vault/accounts/acct_<hash>/cache/*.enc\n(R1.0 wipe-journal ready; R1.3 Vault files)"]
```

Key hardware-verified constraints carried directly into production `apps/mobile/src/`:
1. **Token vs Key Separation (`ADR-002` §3.3)**: Supabase Auth ES256/RS256 access JWTs (~650 B) and refresh tokens live strictly in `SecureTokenStore` (`expo-secure-store` upgraded to pass `keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY`), never inside `ExpoSecureStoreKeyVault`'s `<= 512` B key-only boundary.
2. **Single-Connection SQLCipher Discipline (`ADR-006`)**: `ExpoSqlCipherAdapter` executes `PRAGMA key = "x'<64-hex>'";` -> `PRAGMA cipher_compatibility = 4;` -> `PRAGMA cipher_version;` (fail closed if empty) -> `PRAGMA journal_mode = WAL; PRAGMA synchronous = FULL; PRAGMA foreign_keys = ON;` -> `PRAGMA integrity_check;`. All writes serialize through its FIFO `opQueue` using `BEGIN IMMEDIATE`/`COMMIT`/`ROLLBACK` and `SAVEPOINT` — **never** calling `expo-sqlite`'s `withExclusiveTransactionAsync()` (which opens a second unkeyed handle and fails with `SQLITE_NOTADB`).
3. **Fail-Closed Startup Boot Order (`P2 #1` & Crash-Safe Auth Lock Invariants)**: `runFailClosedBootstrap()` enforces a strict three-step fail-closed sequence on **every** cold launch **before** opening any SQLCipher DB, parsing preferences/diagnostic JSON, or exposing cached Trip/Vault views:
   - **Step A (Pending Wipes First)**: Execute `EncryptedAccountVault.recoverPendingWipes()` unconditionally before reading any other local state file.
   - **Step B (Durable Auth Lock Marker Second)**: Check app-private `auth_lock_marker.json` **before** reopening SQLCipher or evaluating readable offline-expiry fallback. If `auth_lock_marker.json` exists — **including if it is corrupt/unparseable** — fail closed into `LOCKED_REAUTH_REQUIRED`: refuse to open SQLCipher (`VAULT_LOCKED`), idempotently finish deleting any lingering `refresh_token` from `SecureTokenStore` (recovering cleanly from an interrupted lock transition), route directly to `LockedReauthScreen`, and resume `POST /api/v1/account/session-status` whenever online with a still-signed expired `access_token`.
   - **Step C (Normal/Offline DB Open Third)**: Open the active account's SQLCipher DB and mount Trip views **only** when zero pending wipes AND zero `auth_lock_marker.json` exist.
4. **Native Hardening Plugin & Dependencies**: Promote `withAndroidClosureSecurity.cjs` into `apps/mobile/plugins/withAndroidSecurityHardening.cjs` registered in `apps/mobile/app.json` (SQLCipher, `allowBackup="false"`, `tp_backup_rules.xml`, `tp_data_extraction_rules.xml`, `FLAG_SECURE`, `MainActivity.kt` `DisplayMetricsHolder.initDisplayMetrics(this)` + `ReactHost.reload("System fontScale changed")` live Fabric `TextMeasureCache` invalidation on `onCreate` & `onConfigurationChanged`, production `TravelPartnerCryptoModule.kt`, and environment-gated debug-only loopback `networkSecurityConfig` — excluding test-only `embedClosureApp` hooks). Add pinned Expo SDK 52-compatible `expo-file-system` (in `R1.0-B3`) via `expo install`; existing `expo-linking` handles `travelpartner://auth/callback` recovery deep links with zero extra browser OAuth packages required.

### 5.2. Local Encrypted SQLite Schema (`tp_acct_<accountHash>.db`, `user_version = 1`)

Every user account opens an isolated encrypted database file (`tp_acct_<sha256("acct|" + accountId)[:16]>.db`). Unauthenticated pre-sign-in app metadata remains minimal in the non-sensitive shell DB (zero Trip/Account PII).

| Table | Purpose & Key Columns |
| --- | --- |
| `account_profile` | Cached internal `account_id` (PK), `display_name`, `preferred_locale`, `preferred_currency`, `home_timezone`, `session_epoch`, `current_session_id`, `version`, `updated_at`. |
| `sync_meta` | `key TEXT PK`, `value TEXT` (`cursor`, `control_cursor`, `auth_state`, `protocol_state`, `last_synced_at`, `consecutive_failures`, `next_retry_at`). |
| `entitlement_scopes` | `scope_id TEXT PK`, `scope_version INT`, `key_epoch INT`, `status ('ACTIVE'\|'REVOKED')`, `key_locked (0\|1)`, `updated_at TEXT`. |
| `server_trips` | Authoritative server base: `id TEXT PK`, `scope_id`, `mode`, `status`, `title`, `destination_summary`, `notes`, `base_currency`, `currency_registry_version`, `expected_travelers`, `start_timezone`, `end_timezone`, `start_at_utc`, `end_at_utc`, `version (>= 1)`, `deleted_at`, `created_at`, `updated_at`. |
| `pending_operations` | FIFO device outbox: `seq INTEGER PK AUTOINCREMENT`, `operation_id TEXT UNIQUE`, `entity_id`, `scope_id`, `command_type ('trip.create'\|'trip.update'\|'trip.delete')`, `base_version INT NULL`, `payload_json`, `client_created_at`, `status ('PENDING'\|'CONFLICT'\|'FAILED_TERMINAL')`, `error_code`, `error_detail`, `retry_count`. |
| `sync_conflicts` | Preserves non-lossy conflict pairs: `id PK`, `operation_id UNIQUE`, `entity_id`, `scope_id`, `local_draft_json`, `server_snapshot_json`, `server_version`, `resolution_status ('OPEN'\|'RESOLVED'\|'DISCARDED')`, `created_at`. |
| `staging_snapshot_trips` | Temporary staging table used strictly inside atomic `applySnapshotResync` swaps after RFC 8785 JCS SHA-256 verification. |

### 5.3. Sync Command Lifecycle, Retries, and Backoff

1. **Local-First Mutation**: Creating/editing/deleting a Solo Trip writes strictly into `pending_operations` inside a single `ExpoSqlCipherAdapter.withTransactionAsync` call (minting client UUIDv4 `tripId` and `operationId` via native `SecureRandom`). UI immediately re-queries the SQLCipher overlay read model (`server_trips` + `pending_operations`), displaying **`Pending sync`** — never claiming `Synced` optimistically.
2. **Convergence Cycle (`SyncCoordinator.syncOnce()`)**:
   - Single-flight lock prevents overlapping sync cycles across connectivity listeners, app foreground resume, and manual "Sync now" taps.
   - Executes **`pullOnce() -> pushPending() -> pullOnce()`**:
     - If `pullOnce()` finishes with `PARTIAL_PULL` (page budget reached while `has_more = true`), command push pauses cleanly until pull catch-up drains completely (`ADR-004`).
     - `pushPending()` uploads at most one head `PENDING` op per `entity_id` in `seq ASC` order; a head `CONFLICT` or `FAILED_TERMINAL` blocks dependent ops for that `entity_id` while allowing unrelated trips to sync normally.
     - Both `ACK-before-pull` and `pull-before-ACK` (`origin_operation_id` match) execute atomically inside one SQLCipher transaction, rebasing the next dependent `PENDING` op's `base_version` to the confirmed server version.
3. **Retry & Error Disposition Policy**:
   - **Transient (`NETWORK_OFFLINE`, timeout, `5xx`, `503`)**: Keeps operation `PENDING`, increments `retry_count`, schedules bounded exponential backoff with ±20% jitter (`2s, 4s, 8s, 16s, 32s, 64s, 128s`, capped at `300s`), resets backoff immediately on connectivity restoration or manual retry.
   - **`409 IDEMPOTENCY_IN_PROGRESS`**: Keeps operation `PENDING` (zero conflict record), respects `Retry-After` header (minimum `1s`), returns `RETRY_LATER` to retry the exact same `operation_id`.
   - **`409 VERSION_CONFLICT` / `REPREVIEW_REQUIRED`**: Marks head op `CONFLICT`, persists local draft + `server_snapshot` in `sync_conflicts`, updates `server_trips`, surfaces **`Conflict`** badge (blocking precedence: **`Conflict` > `Sync failed` > `Pending sync` > `Synced`**).
   - **`409 SYNC_OPERATION_EXPIRED` (> 120d) / `409 IDEMPOTENCY_MISMATCH` / unrevoked `403 FORBIDDEN`**: Marks head op `FAILED_TERMINAL` (**`Sync failed`**), stops infinite retries, preserves local draft for copy/export/resubmit.
   - **`410 SYNC_CURSOR_EXPIRED`**: Applies attached `entitlement_events` first, runs `GET /api/v1/sync/snapshot` -> JCS SHA-256 verification -> atomic staging swap preserving unconfirmed offline `trip.create` scopes -> incremental catch-up.
   - **`426 SYNC_PROTOCOL_UNSUPPORTED`**: Sets `protocol_state = "UPGRADE_REQUIRED"`, pauses sync, preserves drafts.

### 5.4. Authentication Expiry vs Silent Refresh vs Revocation & Logout Wipe Matrix

| Event | Server / Supabase Auth Signal | Mobile Security & Data Action |
| --- | --- | --- |
| **Routine online access-token expiry** | Local `exp - 60s` or `401 UNAUTHENTICATED` | Run single-flight `POST <AUTH_BASE_URL>/token?grant_type=refresh_token` once. On success, store rotated tokens and retry original request once (if backend still returns `401 SESSION_REVOKED`, immediately execute full wipe below). |
| **Offline JWT expiry / transient refresh failure (IdP unreachable)** | Local `exp` passed while offline (`NETWORK_OFFLINE`, timeout, `5xx`) | Keep `sync_meta.auth_state = "REAUTH_REQUIRED"` (or `"OFFLINE"`), pause sync, **keep encrypted local SQLCipher DB & pending drafts readable offline** during travel (`ADR-004`). Re-run silent refresh (or lock+resolve flow below) as soon as connectivity returns. |
| **Online terminal refresh rejection (including post-`logout?scope=global`)** | Supabase Auth `400`/`401`/`403` (`invalid_grant`, `refresh_token_not_found`, `refresh_token_already_used`, `session_not_found`) | **Crash-safe write-ahead lock + server revocation resolution**: (1) **FIRST**, atomically persist `auth_lock_marker.json` (`tmp -> moveAsync`, non-sensitive `{ state: "LOCKED_REAUTH_REQUIRED", account_id, session_epoch, locked_at_utc }`) **before** deleting any token or starting async cleanup. (2) **ONLY AFTER** the lock marker rename succeeds, delete `refresh_token`, zeroize keys, close SQLCipher (`VAULT_LOCKED`), clear TanStack Query cache, and route to `LockedReauthScreen` (zero Trip/Account PII readable; if force-stopped mid-cleanup, `runFailClosedBootstrap()` enforces `auth_lock_marker.json` before opening SQLCipher and finishes deleting `refresh_token`). (3) Call `POST /api/v1/account/session-status` with `Authorization: Bearer <expired_jwt>`: on **`401 SESSION_REVOKED`**, delete `access_token`, run **immediate full cryptographic wipe (`REMOTE_SESSION_REVOKED`)**, and delete `auth_lock_marker.json`; on **`200 EXPIRED_NOT_REVOKED`**, delete `access_token` and stay locked until owner signs back in; on transient network error, stay locked and retry `session-status` on next reconnect. (4) On fresh sign-in (`bootstrap`), wipe + clear marker if `account_id` differs (`ACCOUNT_SWITCH`) or `session_epoch > locked_session_epoch` (`REMOTE_SESSION_REVOKED`); clear marker, unlock, and sync preserved drafts only if `(account_id, session_epoch)` matches. |
| **Remote session / device revocation (`AC-ACC03` / `AC-NFR-10`)** | `401 SESSION_REVOKED` (bound to signed JWT `session_id` / `iat`) | **Skip refresh; execute immediate fail-closed full account wipe (`REMOTE_SESSION_REVOKED`)**: journal `JOURNALED` -> destroy `account_kek`, `dbkey`, and all `scope_dek`s + zeroize RAM -> `KEYS_DESTROYED` -> close SQLCipher -> delete `.db`/`-wal`/`-shm` + account vault dir + clear all `SecureTokenStore` entries + clear TanStack Query cache -> delete journal entry -> redirect to Sign-In with revoked banner (`ADR-006`). |
| **Explicit user Logout** | Best-effort `POST /api/v1/account/sessions/current/revoke` + `POST <AUTH_BASE_URL>/logout?scope=local` (if online) | Execute identical full account wipe (`LOGOUT`) unconditionally even when offline. |
| **Single-scope revocation (R2-ready seam)** | `entitlement_events` (`status = "REVOKED"`) on `changes` / `410` | Before applying domain changes: mark `entitlement_scopes.key_locked = 1`, destroy `scope_dek` via wipe journal (`SCOPE_SELECTIVE`), purge `server_trips` / `staging_snapshot_trips` / `sync_conflicts` / `pending_operations` for that `scope_id`. |

### 5.5. Mandatory R1.0 Mobile UI & Dynamic Font-Scale Rules

Every R1.0 production screen (`SignIn`, `SignUp`, `RecoverPassword`, `ResetPassword`, `LockedReauth`, `TripsList`, `CreateTrip`, `TripDetail`, `SyncConflict`, `AccountSessions`, `Diagnostics`) MUST:
- Externalize all static UI text in `apps/mobile/src/i18n/en.ts` (preserving Unicode user content).
- Render domain Trip lists and details **strictly from local SQLCipher repository queries** (TanStack Query used only for auth/session/diagnostics network actions, avoiding dual state sources), and fail closed to `LockedReauth` with zero Trip/Account PII whenever `auth_lock_state = "LOCKED_REAUTH_REQUIRED"`.
- Enforce the Android 16 / HyperOS dynamic font-scale layout contract verified in Pass 4 (`closureFontLayout.ts` + `withAndroidClosureSecurity.cjs`): `SafeAreaProvider` + `useSafeAreaInsets()`, explicit Android `fontFamily: "sans-serif"`, `allowFontScaling={true}`, `maxFontSizeMultiplier={2}`, `textBreakStrategy="simple"`, omitted fixed `lineHeight` on scalable text (preventing `CustomLineHeightSpan` cropping under Android 14–16 non-linear scaling), zero column-axis `flexShrink: 1`, zero fixed `height`/`maxHeight` on text containers, soft-break opportunities (`\u200B`) on technical identifiers, `isLargeFont >= 1.35` adaptive padding, `useWindowDimensions().fontScale`-keyed scrollable roots, and `MainActivity.kt` `DisplayMetricsHolder` + `ReactHost.reload` cache invalidation when system `fontScale` changes live in Settings. *(Note: host RNTL checks guard style/layout invariants under mocked `200%` dimensions, while physical Android verification tests real native Fabric rendering up to the test ROM's maximum scale — `145%` on Redmi HyperOS — or `200%` on a `200%`-capable ROM.)*

---

## 6. Integration Points for Promoting Accepted Spike Implementations

No spike code is copied blindly into production; each accepted spike artifact is promoted cleanly into the modular monolith and mobile platform architecture while preserving strict layer boundaries and retiring disposable `/_spike/*` routes once production coverage lands.

| Accepted Spike Artifact | Target Production Location | Required Production Refinements | Disposition & Retirement Trigger |
| --- | --- | --- | --- |
| `backend/tests/integration/spike_auth_data_01/prototype.py` (two-phase account resolution, `PrivateResourceOwnershipAuthorizer`, optimistic update) | `backend/src/travel_partner/modules/accounts/` & `modules/trips/` + `bootstrap/app.py` | Split cleanly into `domain/` (pure Python entities/errors/scope policy), `application/` (use cases + ports), `infrastructure/` (SQLAlchemy ORM/repos), `presentation/` (FastAPI routers/DTOs); add signed-`session_id` `AccountSession` revocation checks and composite `R1PolicyAuthorizer`. | Retire `spike_auth_data_01` after `R1.0-B1` & `R1.0-B2` production RLS matrices pass. |
| `backend/tests/integration/spike_arch_sync_01/prototype.py` (`SyncCursor`, `Xid8Type`, `REPEATABLE READ` + `pg_snapshot_xmin` pull/snapshot, JCS checksum, command execution) | `backend/src/travel_partner/modules/sync/{domain,application,infrastructure,presentation}/` | Replace `/_spike/sync/*` with `/api/v1/sync/*`; wire `Trips` domain fields (`mode`, `status`, `destination_summary`, `base_currency`, `expected_travelers`); pass `response_retention_days = 180` to `IdempotencyService.execute`; use extended `AppError` RFC 9457 extensions instead of ad-hoc `JSONResponse`. | Retire `spike_arch_sync_01` backend prototype after `R1.0-B6` passes. |
| `spike_auth_data_01` & `spike_arch_sync_01` spike migrations | `backend/migrations/versions/0003_*.py` & `0004_*.py` + `platform/schema_manifest.json` | Drop `spike_` prefixes; enforce `uq_trips_id_scope_owner`, composite `fk_trip_memberships_trip_owner`, `uq_trip_memberships_trip_owner`, `fk_entitlement_events_membership`, terminal `REVOKED` `UPDATE` RLS, `ck_trips_scope_format`, `ck_trips_no_delete_while_active`; register module models in `migrations/env.py`. | Remove disposable `alembic_version_spike_*` branches when retiring spike tests. |
| `apps/mobile/tests/spike_arch_sync_01/{sqliteTypes,syncStore,syncCoordinator}.ts` | `apps/mobile/src/platform/database/sqlite.ts` & `apps/mobile/src/platform/sync/{cursor,syncStore,syncCoordinator}.ts` | Extend `SqliteAdapter` with `getAllAsync` + `withTransactionAsync` (strip test-only `simulateHardCrashMidTransaction` from production interface); replace hardcoded `/_spike/sync/*` `fetch` calls with typed `openapi-fetch` `/api/v1/sync/*` client; wire single-flight silent refresh on `401 UNAUTHENTICATED`, immediate full wipe on `401 SESSION_REVOKED`, and bounded exponential backoff. | Keep fault test suite targeting production `SyncStore`/`SyncCoordinator` in `R1.0-B4`, then retire spike copies. |
| `apps/mobile/tests/spike_offsec_doc_00/securityContracts.ts` + `spike_android_closure/{nativeSafePrimitives,nativeAdapters,nativeAndroidCrypto,closureStartupBootstrap}.ts` | `apps/mobile/src/platform/security/{contracts,primitives,keyVault,encryptedVault,nativeCrypto,startupBootstrap}.ts` + `platform/database/sqlcipherAdapter.ts` | Upgrade `SecureTokenStore` to `WHEN_UNLOCKED_THIS_DEVICE_ONLY` (supporting `access_token`, `refresh_token`, `active_account_id`, `device_id`); rename `ClosureCrypto` native module to `TravelPartnerCrypto`; wire `runFailClosedBootstrap()` into `apps/mobile/src/bootstrap/providers.tsx` before DB open; add `expo-file-system`. | Keep security unit tests against production `platform/security/*`; retire `spike_android_closure` UI after `R1.0-B6`. |
| `apps/mobile/tests/spike_android_closure/withAndroidClosureSecurity.cjs` | `apps/mobile/plugins/withAndroidSecurityHardening.cjs` (referenced by `apps/mobile/app.json`) | Split production hardening (SQLCipher, `allowBackup=false`, `data_extraction_rules`, `FLAG_SECURE`, `MainActivity.kt` `DisplayMetricsHolder` + `ReactHost.reload` live `fontScale` Fabric cache invalidation, `TravelPartnerCryptoModule.kt`, env-gated debug loopback `networkSecurityConfig`) cleanly away from test-only `embedClosureApp` (`debuggableVariants = []`, `getUseDeveloperSupport = false`). | Retain closure build script only until `R1.0-B6` verifies real production dev build. |
| `apps/mobile/tests/spike_android_closure/closureFontLayout.ts` | `apps/mobile/src/shared/ui/fontLayout.ts` | Generalize typography/padding/soft-break helpers and `ScalableText` wrapper for all R1.0 production screens (`FoundationShellScreen`, `TripsList`, `CreateTrip`, `TripDetail`, `SyncConflict`, `AccountSessions`). | Supersede spike-only copy in `R1.0-B5`. |

---

## 7. Test Coverage Matrix

Every R1.0 batch must satisfy all applicable test layers below before merging:

| Layer | Target Suites & Tooling | Mandatory Test Cases |
| --- | --- | --- |
| **Backend Unit & Architecture** | `pytest -m "not integration"`, `ruff check`, `ruff format --check`, `mypy --platform linux` & `--platform win32` | Account/Trip domain validation (Unicode, ISO-4217 currency, strict IANA tz, `EXPLORING` default, non-`ACTIVE` delete rule); `resolve_effective_scopes` policy matrix (`role="authenticated"`, `openid`, narrowed `trips:read` write denial, empty/`anon` fail-closed); `JwksTokenVerifier` extraction of signed `session_id`/`sid` + `iat`; `SyncCursor` edge bounds; JCS snapshot checksum parity; `test_layer_boundaries.py` confirming `modules/{accounts,trips,sync}/{domain,application}` import zero FastAPI/SQLAlchemy/SDK modules; log & RFC 9457 error redaction (`0` raw JWTs/session hashes/notes). |
| **Backend Authorization & Anti-Bypass API** | `backend/tests/api/test_accounts_api.py`, `test_trips_api.py`, `test_sync_api.py` | Full two-account + two-device matrix (Alpha Device 1 `S1`, Alpha Device 2 `S2`, Bravo `S3`): `401 UNAUTHENTICATED` (missing/expired JWT on every domain route, missing signed `session_id`/`iat`); **`401 SESSION_REVOKED` anti-bypass** (revoke `S2`, then replay `S2`'s unexpired JWT with omitted device metadata, spoofed Device 1 `device_id`, re-call to `POST /api/v1/account/bootstrap`, AND freshly minted JWT still carrying `S2` -> all return `401 SESSION_REVOKED` while `S1` stays `200`); **`POST /api/v1/account/session-status` expired-JWT revocation resolution** (expired signed `S2` JWT returns `401 SESSION_REVOKED` after global `revoke-all` AND after per-device revoke; returns `200 { "session_status": "EXPIRED_NOT_REVOKED" }` with zero PII when `S2` is still `ACTIVE`; tampered signature, unknown algorithm, or JWT expired `> 180d` returns `401 UNAUTHENTICATED`; all other endpoints still reject the same expired JWT with `401 UNAUTHENTICATED`); **same-second `revoke-all` race** under `FixedClock` -> `401 SESSION_REVOKED`; `403 FORBIDDEN` (unbootstrapped session, deleted account, narrowed `trips:read` token on write, unregistered action); `404 NOT_FOUND` cross-account Trip & Session concealment; `422 VALIDATION_ERROR` (`extra="forbid"`, duplicate JSON keys); `409 VERSION_CONFLICT` / `IDEMPOTENCY_MISMATCH` / `IDEMPOTENCY_IN_PROGRESS` / `SYNC_OPERATION_EXPIRED`; `410 SYNC_CURSOR_EXPIRED` (with attached `entitlement_events`); `426 SYNC_PROTOCOL_UNSUPPORTED`; `503 AUTH_NOT_CONFIGURED`. |
| **Backend PostgreSQL 17 Integration (Real `tp_app` vs `tp_migrator`)** | `pytest -m integration` against isolated `travel_partner_test` (`travel_partner` dev DB untouched) | Alembic `upgrade -> downgrade -> upgrade` 2x idempotency for `0003` & `0004`; `/health/ready` `schema_manifest.json` verification; `tableowner = 'tp_migrator'` & `relrowsecurity = true`; **`tp_app` cross-account membership self-grant & scope-mix attacks** (Account A directly executing `INSERT INTO trip_memberships (trip_id, scope_id, account_id, role, status) VALUES (T_B, 'trip:<T_B>', A, 'OWNER', 'ACTIVE')`, `(T_A, 'trip:<T_B>', A, ...)`, or `(T_B, 'trip:<T_B>', B, ...)` MUST fail closed via composite FK `23503` / `UNIQUE(trip_id)` `23505` / RLS `42501` and leave B's `trips`/`sync_changes` completely invisible); **revoked self-reactivation attack** (`UPDATE trip_memberships SET status='ACTIVE'` and `UPDATE account_sessions SET status='ACTIVE'` on revoked rows MUST affect 0 rows); **`INSERT INTO trips ... RETURNING`** succeeds cleanly inside `trip.create` without `42501` or `42P17` recursion; `tp_app` privilege denials (`DELETE`, `UPDATE sync_watermarks`, `DISABLE RLS`, `DROP POLICY`, `SET ROLE tp_migrator`); single-connection (`pool_size=1`) & 18-task `asyncio.gather` RLS isolation across commit/rollback/exception/cancellation; reversed concurrent commit `xid8` cursor visibility + snapshot tombstone non-resurrection across paginated catch-up; 180-day idempotency replay & concurrent race fencing. |
| **Contract & OpenAPI Drift** | `export_openapi.py --check`, `pnpm run check:api-drift`, `check_repo_hygiene.py`, `test_operational_handoff.py` | Zero OpenAPI / generated TypeScript drift; strict Problem Details schema & extension typing in `apps/mobile/src/platform/api/errors.ts`; zero tracked `docs/` or `.local/` files. |
| **Mobile Encrypted Storage, Auth Client, Refresh & Offline Sync Faults** | Jest (`apps/mobile/tests/`), `tsc --noEmit`, `check:bundle:android` | `SupabaseAuthClient` contract tests against real GoTrue JSON success/error shapes (`signup`, `token?grant_type=password`, `token?grant_type=refresh_token`, `recover`, `PUT /user`, `logout?scope=local|global`) + `validateAuthBaseUrl` strict HTTPS enforcement outside `local`; `ExpoSecureStoreKeyVault` cross-alias `setItemIfAbsent` serialization + `<= 512` B cap; `ExpoSqlCipherAdapter` keyed `BEGIN IMMEDIATE`/`ROLLBACK`/`SAVEPOINT` serialization; `runFailClosedBootstrap()` wipe recovery under corrupt local state AND durable `auth_lock_marker.json` enforcement before SQLCipher open (including corrupt/truncated `auth_lock_marker.json` failing closed to `LOCKED_REAUTH_REQUIRED`); single-flight silent refresh on `401 UNAUTHENTICATED` (never triggered on `401 SESSION_REVOKED`); **global-logout / expired-access-token terminal refresh rejection & interrupted-cleanup sequence** (Device 2 offline until `access_token` expires -> Device 1 `revoke-all` + `logout?scope=global` -> Device 2 reconnects -> proactive refresh fails `400 invalid_grant` -> atomic `auth_lock_marker.json` write FIRST -> **simulated crash/force-stop BEFORE `refresh_token` deletion & DB close** -> offline cold restart proves `runFailClosedBootstrap()` NEVER opens SQLCipher or falls back to readable offline mode, finishes deleting `refresh_token`, and renders `LockedReauth` -> online reconnect resumes `POST /api/v1/account/session-status` `401 SESSION_REVOKED` -> immediate full cryptographic wipe + marker removal; PLUS `200 EXPIRED_NOT_REVOKED` stays locked -> fresh sign-in with bumped `session_epoch` wipes vs matching `session_epoch` clears marker, unlocks & syncs drafts; PLUS different-account re-sign-in wipes prior account); `SyncStore` + `SyncCoordinator` full fault matrix (`ACK-before-pull`, `pull-before-ACK`, dependent rebase, `409` conflict preservation, `409 IDEMPOTENCY_IN_PROGRESS`, `410` checksum mismatch abort & staging swap preserving brand-new offline creates, `401 UNAUTHENTICATED` offline draft preservation vs `401 SESSION_REVOKED` immediate cryptographic wipe, `426` upgrade state, badge precedence `Conflict > Sync failed > Pending sync > Synced`, exponential backoff). |
| **Mobile UI & Dynamic Font-Scale Layout Invariants** | RNTL (`@testing-library/react-native`) | Every R1.0 screen (`SignIn`, `SignUp`, `RecoverPassword`, `ResetPassword`, `LockedReauth`, `TripsList`, `CreateTrip`, `TripDetail`, `SyncConflict`, `AccountSessions`, `Diagnostics`) renders all required English states (`loading`, `empty`, `error`, `offline`, `pending sync`, `synced`, `conflict`, `reauth_required`, `locked_reauth_required` showing zero Trip/Account PII + "Wipe Local Data & Sign Out", email-confirmation-pending, invalid credentials, password recovery), zero `act(...)` warnings, plus mocked `200%` layout/style invariant assertions on `360dp` and `407dp` viewports (explicit Android `sans-serif`, zero vertical `flexShrink: 1`, zero fixed text heights, zero overflowing unbreakable tokens — explicitly treated as static/mocked regression checks, not native Fabric rendering proof). |
| **Physical Android Device E2E & Live Supabase Auth Verification (`R1.0-B6`)** | Production Android dev build (`com.travelpartner.mobile`) over Wireless/USB ADB (`adb reverse tcp:8000` + `tcp:8001`) + Live Staging Supabase Auth Smoke | **1. Local physical Android E2E** (against `dev_supabase_auth_stub.py` + FastAPI + PostgreSQL 17): native sign-up/sign-in -> `POST /api/v1/account/bootstrap` -> Mode A (`tcp:8000` removed, `delta=0`) & Mode B (Airplane Mode ON, `delta=0`) offline create -> force-stop -> reconnect sync -> PostgreSQL 17 `psql` check -> cold device reboot (`BOOT_COUNT + 1`, `createIfMissing: false`) -> offline read -> per-device & `revoke-all` `401 SESSION_REVOKED` wipe **including expired-access-token + global-logout refresh rejection -> atomic `auth_lock_marker.json` persistence -> `am force-stop` + offline cold restart confirming `LockedReauth` (zero readable cached trips, SQLCipher not reopened) -> online reconnect `session-status` immediate full wipe** -> cold & live Settings font-scale check (recording exact observed OS `font_scale`, e.g., `1.45` HyperOS OEM max or `2.0` on a `200%`-capable ROM) -> flash `.db` header + `logcat` `0`-leak audit.<br>**2. Pre-Staging Live Supabase Auth Smoke**: Configure Supabase project asymmetric JWT Signing Key (`ES256`/`RS256`) + redirect `travelpartner://auth/callback`; verify FastAPI `JwksTokenVerifier` discovers live `/.well-known/jwks.json`; verify real Supabase Auth `signup` -> `token?grant_type=password` -> `POST /api/v1/account/bootstrap` -> `token?grant_type=refresh_token` -> `POST /api/v1/account/sessions/current/revoke` + `logout?scope=local` and `logout?scope=global` refresh-rejection -> `POST /api/v1/account/session-status` -> `401 SESSION_REVOKED`; record live status honestly in `r1-0-walking-skeleton-evidence.md` (never claiming live cloud pass from local stub runs). |

---

## 8. Small Implementation Batches, Dependencies, and Completion Evidence

Work executes strictly at **maximum WIP = 2** in small, reviewable batches (`R1.0-B0` -> `R1.0-B6`).

```mermaid
flowchart LR
  B0["R1.0-B0\nClose Gate A\n(AC-AD-08 Redmi + ADRs)"] --> B1["R1.0-B1\nBackend Auth/Errors &\nAccounts / Sessions"]
  B1 --> B2["R1.0-B2\nBackend Solo Trips &\nSync Protocol"]
  B1 --> B3["R1.0-B3\nMobile Contracts &\nEncrypted Storage Promotion"]
  B2 --> B3
  B2 --> B4["R1.0-B4\nMobile Sync Engine,\nRefresh & Revocation"]
  B3 --> B4
  B4 --> B5["R1.0-B5\nMobile R1.0 Auth/Trip UI &\n200% Layout Flows"]
  B5 --> B6["R1.0-B6\nPhysical Android E2E,\nLive Auth Smoke & Cleanup"]
```

| Batch | Dependencies | Exact Deliverables | Completion Evidence Required | Rollback / Containment |
| --- | --- | --- | --- | --- |
| **`R1.0-B0`** *(Gate Prerequisite — **COMPLETED `2026-12-04`**)* | Host-approved font patch (`9fff12d`) + `v1.2` auth clarification (`006dd37`) + Redmi available | Rebuilt closure APK (Pass 4 SHA-256 `9c015482...` adding `MainActivity.kt` `DisplayMetricsHolder` + `ReactHost.reload` Fabric cache invalidation), verified zero clipping visually and via `uiautomator` across cold launch and live in-process Settings transitions at the Redmi HyperOS OEM max (`1.45 -> 1.0 -> 1.45`), formalized `AC-AD-08` OEM-maximum hardware acceptance (tracking native `200%` Fabric rendering as a deferred hardware limitation), recorded evidence, and accepted `ADR-002`, `ADR-004`, `ADR-005`, `ADR-006`. | **Complete**: Updated `arch-01-physical-device-plan.md`, `android-physical-closure-evidence.md` (amended `AC-AD-08: PASS`), `androidDevicePreflight.ts`, accepted `ADR-002`–`ADR-006`, `GATE-A-PASSED`. | Zero production code touched; isolated to closure harness and docs. |
| **`R1.0-B1`** *(Backend Auth/Errors & Accounts/Sessions — **ACCEPTED `0d6f1ff`**)* | `R1.0-B0` | Extend `core/errors.py` & `api/errors.py` (`SESSION_REVOKED`, `SYNC_*`, RFC 9457 `extensions`); add `TP_AUTH_SESSION_ID_CLAIMS` and extend `Principal` + `JwksTokenVerifier` with signed `session_id`/`sid`, `issued_at`, `token_role`, and bounded `allow_expired_within_seconds` mode strictly for `session-status`; add migration `0003` (`accounts`, `account_sessions` keyed by `external_session_id_hash`, terminal `REVOKED` RLS) + `schema_manifest.json`; build `modules/accounts/` (`bootstrap`, `session-status`, `GET/PATCH /account`, `sessions`, `current/revoke`, `{id}/revoke`, `revoke-all`, `resolve_effective_scopes`) + composite `R1PolicyAuthorizer`; export `contracts/openapi.json`. | **Accepted (`0d6f1ff`)**: 242 fast backend tests, 42 PostgreSQL 17.11 integration tests (`travel_partner_test`), Ruff, Linux+Windows `mypy`, OpenAPI/TS drift, hygiene, and 72 mobile tests passed ([evidence](r1-0-walking-skeleton-evidence.md#2-r10-b1-verification-evidence-0d6f1ff)). | Alembic `downgrade 20261025_0002`; routes isolated to `modules/accounts/`. |
| **`R1.0-B2`** *(Backend Solo Trips & Sync Protocol — **ACCEPTED `c1aa530`**)* | `R1.0-B1` | Add migration `0004` (`trips` with `uq_trips_id_scope_owner`, `trip_memberships` with composite `fk_trip_memberships_trip_owner` + `UNIQUE(trip_id)` + acyclic RLS DAG + terminal `REVOKED` `UPDATE` RLS, `sync_changes`, `entitlement_events` with composite FK, `sync_watermarks`) + `schema_manifest.json`; build `modules/trips/` (`GET /api/v1/trips*`) & `modules/sync/` (`POST /commands`, `GET /changes`, `GET /snapshot`, `response_retention_days=180`); export `contracts/openapi.json`. | **Accepted (`c1aa530`)**: 248 fast backend tests, 46 PostgreSQL 17.11 integration tests (`travel_partner_test`), Ruff, Linux+Windows `mypy`, OpenAPI/TS drift, hygiene, and 72 mobile tests passed ([evidence](r1-0-walking-skeleton-evidence.md#3-r10-b2-verification-evidence-c1aa530)). | Alembic `downgrade 20261204_0003`; isolated module routers. |
| **`R1.0-B3`** *(Mobile Contracts, Supabase Auth Client & Encrypted Storage Promotion — **ACCEPTED `93d1d33`**)* | `R1.0-B2` *(security & auth-client promotion may prep in parallel once `B1` lands; final contract sync waits for `B2`)* | Regenerate `contracts/generated/openapi.d.ts`; extend `apps/mobile/src/bootstrap/config.ts` (`EXPO_PUBLIC_AUTH_BASE_URL` strict HTTPS guard, `EXPO_PUBLIC_AUTH_PUBLISHABLE_KEY`, `EXPO_PUBLIC_AUTH_REDIRECT_URL`); implement `SupabaseAuthClient` (`apps/mobile/src/platform/auth/authClient.ts` for ordinary GoTrue REST endpoints); extend `TravelPartnerApiClient` & `ApiProblemError` (RFC 9457 extensions); add `expo-file-system` (Expo SDK 52 compatible); create `plugins/withAndroidSecurityHardening.cjs` (including `MainActivity.kt` `DisplayMetricsHolder` + `ReactHost.reload` live `fontScale` cache invalidation) & wire `app.json`; promote `SecureTokenStore` (`WHEN_UNLOCKED_THIS_DEVICE_ONLY`), `ExpoSecureStoreKeyVault`, `ExpoSqlCipherAdapter`, `EncryptedAccountVault`, and `runFailClosedBootstrap()` (enforcing `recoverPendingWipes()` first, then durable atomic `auth_lock_marker.json` check — failing closed on present or corrupt marker — before opening SQLCipher). | **Accepted (`93d1d33`)**: 96 mobile tests, 3 operational handoff tests, `tsc --noEmit`, OpenAPI/TS drift, `expo install --check`, pre-bundle privileged-key probe & clean Android Hermes bundle (`3.71 MB`), and hygiene passed ([evidence](r1-0-walking-skeleton-evidence.md#4-r10-b3-verification-evidence-93d1d33)). | Production shell routes still functional; plugin toggleable before native release. |
| **`R1.0-B4`** *(Mobile Production Sync Engine, Refresh, Lock & Revocation — **ACCEPTED `9385bff`**)* | `R1.0-B2`, `R1.0-B3` | Promote `SyncStore` & `SyncCoordinator` into `apps/mobile/src/platform/sync/`; wire typed `/api/v1/sync/*` & `/api/v1/account/session-status` clients, connectivity/foreground sync trigger, exponential backoff + `Retry-After`, single-flight `SupabaseAuthClient.refreshSession` on `401 UNAUTHENTICATED`, session-bound credential dispatch & lifecycle fencing across account switches/logout, crash-safe write-ahead `auth_lock_marker.json` (`tmp -> moveAsync` **before** token deletion/cleanup) + upfront two-phase `pending_credential_cleanup.json` + protected-data lock (`VAULT_LOCKED`, SQLCipher closed) + `POST /api/v1/account/session-status` revocation resolution + post-reauth `(account_id, session_epoch)` verification on terminal refresh rejection, immediate full cryptographic wipe on `401 SESSION_REVOKED`, explicit logout (`current/revoke` + `SupabaseAuthClient.signOut("local")` + unconditional local wipe), and `account_profile` persistence. | **Accepted (`9385bff`)**: 120 mobile tests (default Windows UTF-8 env), 3 operational handoff tests, `tsc --noEmit`, OpenAPI/TS drift, `expo install --check`, Android Hermes bundle (`3.72 MB`), and hygiene passed ([evidence](r1-0-walking-skeleton-evidence.md#5-r10-b4-verification-evidence-9385bff)). | Isolated inside `platform/sync/`, `platform/auth/`, & `platform/security/`. |
| **`R1.0-B5`** *(Mobile R1.0 Native Auth/Trip UI & Local-First Flows — **ACCEPTED `5d462b0`**)* | `R1.0-B4` | Add dev-only GoTrue/JWKS parity stub (`backend/scripts/dev_supabase_auth_stub.py`, outside `backend/src/`); promote `shared/ui/fontLayout.ts`; add English copy to `i18n/en.ts`; build native English auth & trip screens (`SignIn`, `SignUp`, `RecoverPassword`, `ResetPassword` + `travelpartner://auth/callback` via `+native-intent.ts`, `app/auth/callback.tsx`, and existing `expo-linking`, `LockedReauth`, `TripsList`, `CreateTrip`, `TripDetail`, `SyncConflict`, `AccountSessions`) wired to `runFailClosedBootstrap()`, `SupabaseAuthClient`, and SQLCipher overlay repository. | **Accepted (`5d462b0`)**: 145 mobile tests across 20 suites (0 `act(...)` warnings), TypeScript, OpenAPI/TS drift, Android JS/Hermes bundle (`3.98 MB`), 250 backend fast tests (including GoTrue/JWKS parity stub & 3 operational handoff tests), Ruff, Linux+Windows `mypy`, hygiene, and diff checks passed ([evidence](r1-0-walking-skeleton-evidence.md#6-r10-b5-verification-evidence-5d462b0)). | Feature routes cleanly modularized under `app/` and `src/features/`. |
| **`R1.0-B6`** *(Physical Android E2E, Live Supabase Auth Smoke & Spike Cleanup — **READY FOR FINAL SIGN-OFF**)* | `R1.0-B5` | Run production Android dev build E2E on physical Android phone against local parity stack (`adb reverse tcp:8000` + `tcp:8001`: sign-up/sign-in -> bootstrap -> Mode A & Mode B offline create -> sync -> cold reboot -> offline read -> per-device & `revoke-all` `401 SESSION_REVOKED` wipe **including expired-access-token + global-logout refresh rejection -> atomic `auth_lock_marker.json` persistence -> `am force-stop` + offline cold restart confirming `LockedReauth` without reopening SQLCipher -> online reconnect `session-status` immediate wipe** -> cold & live Settings font-scale check recording exact OS `font_scale` -> `logcat`/flash audit); execute pre-staging live Supabase Auth smoke checklist (asymmetric JWT Signing Key `ES256`/`RS256` live JWKS check + real GoTrue `signup`/`password`/`refresh`/`logout?scope=local|global` + `/api/v1/account/bootstrap` & `/session-status`, recording live pass or explicit `NOT RUN` before staging promotion); publish `engineering/r1-0-walking-skeleton-evidence.md`; retire superseded `spike_auth_data_01`, `spike_arch_sync_01`, `spike_android_closure`, and mobile `spike_offsec_doc_00` prototypes. | **Ready for Final Sign-Off (`2026-12-07`)**: Device-independent prep (`3e11d87`/`d770f4a`), production `com.travelpartner.mobile` APKs, **all 7 physical Android E2E categories (`8d02d90`, accepted at OEM max `1.45` across all 11 screens)**, **all 10 live non-production Supabase Auth checks (`f8af89b`/`a73a918`, accepted, `exit 0`)**, and **gated legacy spike retirement & concurrency test ports (`b76566a`/`4ceec22`: `254` fast backend + `31` Postgres 17 integration + `113` mobile tests, byte-identical Android bundle, historical Gate A evidence preserved)** all PASSED ([runbook](r1-0-b6-runbook.md), [evidence](r1-0-walking-skeleton-evidence.md#7-r10-b6-device-independent-verification-evidence-3e11d87)). Physical `200%` font scaling, StrongBox, iOS, and live-email native recovery callback delivery remain explicit deferred/staging checks. | Completed strictly after physical (`8d02d90`) and live Supabase (`a73a918`) acceptance (`b76566a`). |

---

## 9. Gate A Closure Status & Accepted Hardware Limitations

`R1.0-B0` (Gate A closure) is complete on `2026-12-04`, all design and authentication decisions (including crash-safe write-ahead `auth_lock_marker.json` persistence, startup enforcement, and global-logout revocation resolution) are frozen in `v1.5`, and `ADR-002`, `ADR-003`, `ADR-004`, `ADR-005`, and `ADR-006` are `Accepted`. Production coding for **`R1.0-B1`** starts strictly once technical review signs off on this `v1.5` plan.

Explicitly accepted hardware limitations carried forward from Gate A (never conflated with host tests):

1. **Native `200%` Android Fabric Font-Scale Verification**: Physical Android verification on the Xiaomi Redmi Note 13 Pro+ 5G (`Android 16 / API 36`, `HyperOS OS3.0.302.0.WNOMIXM`) verified zero clipping across cold launches and live in-process Settings transitions (`1.45 -> 1.0 -> 1.45`, Pass 4 APK `9c015482...`) at the HyperOS Display Text Size XXL OEM maximum (`font_scale = 1.45`), satisfying amended `AC-AD-08` ([arch-01-physical-device-plan.md](spikes/arch-01-physical-device-plan.md#5-physical-device-acceptance-criteria-ac-ad-01ac-ad-08), [android-physical-closure-evidence.md](spikes/android-physical-closure-evidence.md)). Because host Jest/RNTL tests inspect mocked dimensions and style invariants rather than native Fabric rendering, **native `200%` (`font_scale = 2.0`) Android Fabric rendering remains explicitly unverified on physical hardware** and is deferred to a `200%`-capable Android 14–16 device (e.g., AOSP/Pixel) prior to general release.
2. **StrongBox Hardware Attestation**: Physical Redmi verification confirmed KeyMint 2.0 Hardware TEE (`TRUSTED_ENVIRONMENT`, `isInsideSecureHardware=true`, `hasStrongBoxFeature=false`); StrongBox remains opportunistic on hardware advertising `FEATURE_STRONGBOX_KEYSTORE`.
3. **iOS Physical-Device Verification**: Keychain, SQLCipher, `NSURLIsExcludedFromBackupKey`, and iOS Dynamic Type remain deferred to macOS / EAS + physical iOS hardware.
