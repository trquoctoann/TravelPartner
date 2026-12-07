# `R1.1 Explore & Plan` — Implementation Plan

| Attribute | Value |
| --- | --- |
| Milestone / Target | **`R1.1 Explore & Plan`** (multi-leg route exploration, comparison, finalization, structured trip planning, budget baseline/forecast, and places/wishlist on top of accepted `R1.0`) |
| Document Status | **Proposed (`v1.0`, `2026-12-07`) — Ready for Technical Review & `R1.1-B0` DoR Sign-Off** *(zero production R1.1 feature code started)* |
| Accepted `R1.0` Baseline | **`ab72091`** ([R1.0 Walking Skeleton Plan](r1-0-walking-skeleton-plan.md), [R1.0 Verification Evidence](r1-0-walking-skeleton-evidence.md)) |
| Foundation & Gate A Baselines | `BASE-READY` (`a384cc6`, [base-ready-evidence.md](base-ready-evidence.md)), [ADR-002 (Accepted)](adr/002-mobile-native-architecture-and-local-storage.md), [ADR-003 (Accepted)](adr/003-postgres-rls-and-data-access.md), [ADR-004 (Accepted)](adr/004-sync-protocol-and-offline-engine.md), [ADR-005 (Accepted)](adr/005-route-time-and-money-invariants.md), [ADR-006 (Accepted)](adr/006-offline-security-and-private-vault-storage.md) |
| `R1.1` Pre-Slice Discovery | `MAP-01` — [MAP-01 Discovery Evidence](spikes/map-01-evidence.md), [ADR-008 (Proposed)](adr/008-map-geocoding-routing-and-fallback.md); `ROUTE-01` / `TIME-01` — [Evidence](spikes/route-01-time-01-evidence.md); `MONEY-01` — [Evidence](spikes/money-01-evidence.md) |
| Owners | Technical Architect / Tech Lead + Backend + Mobile + QA |

> [!IMPORTANT]
> **Hard Readiness Gate & Scope Discipline**:
> 1. **Zero production `R1.1` feature code** (`backend/src/`, `backend/migrations/`, `contracts/`, `apps/mobile/src/`, `apps/mobile/app/`, `apps/mobile/app.json`, lockfiles) starts until technical review signs off on this plan and [ADR-008](adr/008-map-geocoding-routing-and-fallback.md).
> 2. **Do not reopen completed foundation or Gate A discovery** (`ADR-002`–`ADR-006` remain frozen and reused verbatim; `ADR-007` remains reserved for `JOB-01` prior to `R1.2`).
> 3. **Carried-Forward `R1.0` Deferrals** (preserved with explicit target gates — not blocking `R1.1` coding start):
>    - Native Android recovery callback delivery from a live Supabase Cloud email (`PENDING_NATIVE_RUNTIME` -> staging Android build on physical hardware).
>    - Native `200%` (`font_scale = 2.0`) physical Android Fabric font-scale verification (`DEFERRED HARDWARE CHECK` -> `200%`-capable Android 14–16 hardware prior to GA).
>    - StrongBox hardware keystore attestation (`DEFERRED HARDWARE CHECK` -> StrongBox-capable hardware when available).
>    - iOS physical-device verification (`NOT RUN` -> macOS / EAS + physical iOS hardware prior to iOS release).

---

## 1. Scope, Boundaries, and Exact Requirement Traceability

### 1.1. In-Scope for `R1.1 Explore & Plan` (Solo Owner MVP)

Deliver the full offline-first Solo exploration, comparison, finalization, structured multi-leg planning, three-view budget baseline/forecast, and places/wishlist journey:

```mermaid
flowchart LR
  E["1. Explore\nCandidateRoute + MainStops\nN-1 CandidateTransits\n4-Level Estimates & FX"] --> C["2. Compare\nComparison Matrix vs Anchor\nGroup / Per-Person / Per-Day\nCompleteness Gate"]
  C --> F["3. Finalize / Shortcut\nFinalizeCandidateRoute OR\nStartPlanningFromKnownRoute\nReturnTripToExploring Lineage"]
  F --> P["4. Structured Plan\nTripLeg (incl. 0-night)\nN-1 InterLegTransit + Boundary\nDayTripDestination + Budget Views"]
  P --> S["5. Structural Preview/Apply\nPreviewStructureChange ->\nApplyStructureChange\nSolo Offline RepreviewRequired"]
  P --> W["6. Places & Wishlist\nGeoapify/Dev Search + Manual\n100m Dedup + Shared City Wishlist\nProgressive MapLibre View"]
```

### 1.2. Explicitly Out of Scope for `R1.1` (With Preserved Integration Hooks)

- **`R1.2 Execute Solo`**: Concrete daily timeline UI (`ScheduleItem` CRUD), `Today View`, `HardBooking` creation/management UI, `Checklist`, `Ripple Shift`, manual disruption recovery, and `JOB-01` / `ADR-007` background trip-lifecycle auto-transitions. *(Hook preserved in `R1.1`: `PreviewStructureChange` / `ApplyStructureChange`, `NeedsReviewEntry`, and `TripBudgetState` already model and protect `HardBooking` / `Booking` / `ScheduleItem` records so `R1.2` plugs in without breaking schema or domain contracts.)*
- **`R1.3 Vault / Money / Reminder`**: `DOC-01` private document upload/scan/quota pipeline, `Expense` / `Refund` actual-spending ledger UI (`ActualSpending` stays strictly `0`/separate from estimates in `R1.1`), and local OS reminders. *(Hook preserved in `R1.1`: `InitialTargetBaseline`, `CurrentForecast`, and `ActualSpending` remain strictly separated; `Booking` replacement and non-double-counting invariants are promoted from `MONEY-01`.)*
- **`R2 / R3`**: Multi-member group roles (`Editor`/`Member`/`Ghost`), voting, Group Cash Pools (`MONEY-02`), Public Share, Visa Export, OCR, Price Tracking, and community opt-in pricing baselines. *(In `R1.1`, `assumed_traveler_count` is strictly a per-route budget assumption per `BR-01.6` and never alters `trip_memberships`.)*

### 1.3. Exact `BR` / `EC` / `AC` / `NFR` / `ASR` Traceability Matrix

| Capability Area | Business Rules & Edge Cases | Mandatory `[R1]` Acceptance Criteria | Key NFRs / ASRs |
| --- | --- | --- | --- |
| **Candidate Routes, Stops, Transits, 0-Night, Day-Trips, Waypoints & Same-City Rules** | `BR-01.10`, `BR-01.13`, `BR-01.15`, `EC-01.3`–`EC-01.7` | `AC-01.2`, `AC-01.5`–`AC-01.8`, `AC-01.10`–`AC-01.17`, `AC-01.20`–`AC-01.21` | `ASR-03`, `ASR-14`, `ASR-15`, `NFR-27` |
| **4-Level Estimates, FX Snapshots, Anchor & Comparison Matrix** | `BR-01.1`–`BR-01.9`, `BR-01.11`–`BR-01.12`, `BR-07.1`, `EC-01.2`, `EC-01.5` | `AC-01.1`, `AC-01.3`, `AC-01.4`, `AC-01.9`, `AC-07.8` | `ASR-07`, `NFR-20`, `NFR-22`, `NFR-28` |
| **Finalization (`EXPLORING -> PLANNING`), Known-Route Shortcut & Return to Exploring** | `BR-ST01`, `BR-ST04`, `BR-01.9`, `BR-01.14`, `BR-07.13`, `EC-01.1` | `AC-01.18`, `AC-01.19`, `AC-01.22`–`AC-01.24`, `AC-ST01`–`AC-ST03`, `AC-ST09`–`AC-ST10`, `AC-07.7` | `ASR-03`, `ASR-04`, `ASR-07` |
| **Legs, Day-Trips, `N-1` Inter-Leg Transits, Boundary Transits & Transit Comparison** | `BR-ST01`–`BR-ST02`, `BR-04.2`, `BR-04.6`, `BR-04.8`, `BR-04.11`, `BR-04.15`–`BR-04.17`, `EC-04.3`, `EC-04.9`–`EC-04.14` | `AC-04.7`–`AC-04.11`, `AC-04.14`–`AC-04.17`, `AC-04.20`–`AC-04.22`, `AC-04.24`, `AC-ST01`–`AC-ST02` | `ASR-03`, `ASR-06`, `ASR-14` (`<= 30` legs, `<= 90` days) |
| **Two-Phase `PreviewStructureChange -> ApplyStructureChange`, Data Preservation & Offline `RepreviewRequired`** | `BR-ST08`–`BR-ST10`, `BR-04.14`–`BR-04.17`, `BR-08.3`, `EC-04.1`–`EC-04.2`, `EC-04.8`, `EC-04.10`–`EC-04.14` | `AC-04.6`, `AC-04.8`, `AC-04.12`, `AC-04.18`–`AC-04.20`, `AC-ST04`–`AC-ST05`, `AC-ST08`, `AC-ST11`–`AC-ST12`, `AC-NFR-01`–`AC-NFR-03` | `ASR-02`, `ASR-04`, `ASR-05`, `NFR-05`–`NFR-09` |
| **Places, 3-Step 100m Deduplication, Shared City Wishlist & Manual/Offline Fallback** | `BR-03.1`–`BR-03.5`, `BR-03.7`, `BR-03.9`–`BR-03.10`, `BR-04.9`, `EC-03.1`–`EC-03.3` | `AC-03.1`, `AC-03.2`, `AC-03.8`–`AC-03.10`, `AC-04.23`, `AC-NFR-06`, `AC-NFR-08` | `ASR-01`, `ASR-09`, `ASR-11`, `NFR-20`, `NFR-23`, `NFR-27` |

---

## 2. Domain Model, Module Layout, and Non-Negotiable Invariants

### 2.1. Backend Modular Monolith Layout (`backend/src/travel_partner/modules/`)

Respects all AST layer boundaries in `backend/tests/architecture/test_layer_boundaries.py` (`domain/` pure Python; `application/` zero FastAPI/SQLAlchemy/SDKs; `platform/models.py` never imports `modules.*`):

| Module | Layer Responsibility in `R1.1` | Promoted Spike Source |
| --- | --- | --- |
| `modules/exploration/` | `CandidateRoute`, `CandidateMainStop`, `CandidateTransit`, `CandidateDayTrip`, `RouteCostLine`, completeness gate, 4-level cost rollup, Anchor comparison matrix, country re-entry warnings. | `spike_route_time_01/route_prototype.py` (Exploring) + `spike_money_01/money_prototype.py` (4-level rollup) |
| `modules/itinerary/` | `TripPlan` (`plan_revision`), `TripLeg`, `InterLegTransit`, `TripBoundaryTransit`, `TransitOption`/`Segment`/`Waypoint`, `DayTripDestination`, `NeedsReviewEntry`, two-phase `PreviewStructureChange -> ApplyStructureChange`, `assert_plan_invariants()`, and `TIME-01` temporal/DST/date-materialization primitives. | `spike_route_time_01/route_prototype.py` (Planning) + `time_prototype.py` |
| `modules/finance/` | `Money` (`int` minor units, `iso4217-subset/v1`), `FxRateSnapshot` (`NUMERIC(24,12)`), `TripBudgetState`, immutable `InitialTargetBaseline` (`UNSET -> SET` set-once per `EC-01.1`), monotonic `CurrentForecast` (`forecast_revision` + `ForecastRevisionSnapshot`), `BudgetEstimateItem`, anti-double-count contract with future `Booking`/`Actual` layers. | `spike_money_01/money_prototype.py` (Money + FX + Baseline/Forecast slice) |
| `modules/places/` | `Place` (canonical/provider or private `Unverified` manual), `TripWishlistItem` (shared per city across non-adjacent legs, per-leg scheduled status), 3-step 100m Vietnamese diacritic-insensitive deduplication, `PlaceSearchProvider` & `RoutingEstimatorProvider` ports + `ADR-008` adapters (`Geoapify`, `Photon`/`Nominatim` dev, `HaversineRoutingEstimator`, `Disabled`). | New in `R1.1` per [ADR-008](adr/008-map-geocoding-routing-and-fallback.md) |
| `modules/trips/` & `modules/sync/` | Extended trip lifecycle transitions (`EXPLORING <-> PLANNING`, `start_known_route`), `R1.1` command dispatch inside single `POST /api/v1/sync/commands`, `xid8` change feed & snapshot `v2` expand/contract, `R1PolicyAuthorizer` action registrations, and extended `ALLOWED_PROBLEM_EXTENSION_KEYS`. | Extends accepted `R1.0` modules |

### 2.2. Six Explicitly Preserved Domain Invariants

1. **Exact `N -> N - 1` Transit Continuity (`BR-01.15`, `BR-04.15`, `ADR-005`)**:
   - Both `CandidateRoute` (`N` `CandidateMainStop`s) and `TripPlan` (`N` `TripLeg`s) require `N >= 1` and **strictly `N - 1`** active internal connecting transit blocks linking consecutive pairs `(i, i + 1)` (`N = 1` -> `0` internal transits).
   - `TripBoundaryTransit` (`START`: trip origin -> Leg 1; `END`: Leg N -> trip return, created only when locations differ) lives outside `N - 1` while honoring the exact same option/estimate/booking/impact-preview rules.
2. **Strict Entity Distinction — Zero-Night Main Stops, Day-Trips, Transit Waypoints & Same-City Rules (`BR-01.10`, `BR-01.13`, `BR-04.2`, `BR-04.17`)**:
   - **Zero-night Main Stop / `TripLeg`**: Valid (`nights == 0`, `requires_lodging == False`) for intentional en-route visits (`Tokyo -> Kamakura (0 nights) -> Kyoto`) or 1-day trips (`Bangkok (0 nights)`), with zero missing-lodging warnings.
   - **Adjacent vs. Non-Adjacent Same-City Rule**: Adjacent same-city Main Stops/Legs are **forbidden** and require explicit merge confirmation (multiple hotels belong under one `TripLeg`); non-adjacent repeats (`Tokyo -> Kyoto -> Tokyo`) remain distinct ordered stops/legs sharing one city Wishlist.
   - **Day-Trip (`CandidateDayTrip` / `DayTripDestination`)**: Always `0` independent nights, attached to exactly one base stop/leg for round-trip return, **never** creates a `TripLeg` or increments `N - 1`, and can be promoted (`PromoteDayTripToTripLeg`) by `Owner` (splitting base leg mid-stay and moving activities/bookings without duplication; reverse `TripLeg -> DayTrip` demotion rejected with `TRIP_LEG_TO_DAY_TRIP_UNSUPPORTED`).
   - **Transit Waypoint (`TransitWaypoint`)**: Strictly an internal transfer/layover node inside `TransitSegment`/`TransitOption` (including airport transit-hotel layovers); **never** creates a Main Stop or `TripLeg`. Overnight transits (`ON_TRANSPORT` | `TRANSIT_LODGING`) count toward `total_days - 1` without duplicating destination lodging.
3. **Strict Separation of Estimates, Bookings, and Actual Expenses (`BR-01.9`, `BR-07.13`, `AC-07.7`, `ADR-005`)**:
   - `RouteCostLine` (Exploring) and `BudgetEstimateItem` (Planning) store **estimates only** — they never auto-convert into `Booking`s or `Expense` actuals.
   - `TripBudgetState` maintains three strictly separate views: **`InitialTargetBaseline`**, **`CurrentForecast`** (where confirmed `R1.2` `Booking`s replace their linked `BudgetEstimateItem` once and `included_in_main_ticket = True` lines cannot link conflicting bookings), and **`ActualSpending`** (`0` in `R1.1`; strictly derived from `R1.3` `Expense`/`Refund` ledger records that never enter `CurrentForecast`).
   - All money fields use exact integer minor units (`BIGINT` / Python `int` / TS `BigInt`), uppercase ISO-4217 code + `currency_registry_version = "iso4217-subset/v1"`, canonical decimal-string wire serialization, and immutable `FxRateSnapshot` (`NUMERIC(24, 12)`).
4. **Finalization Lineage & Budget Baseline/Forecast Preservation (`BR-ST01`, `BR-ST04`, `EC-01.1`, `AC-01.18`–`AC-01.24`)**:
   - **`FinalizeCandidateRoute`**: Enforces completeness gate (boundaries, 1:1 primary day budget contexts `1..total_days`, `sum(nights) + sum(overnight_nights) == total_days - 1`, stop & non-included transit estimates), creates a versioned `TripPlan` linked to `source_candidate_route_id`, locks **`InitialTargetBaseline` (`status = "SET"`)** on first standard finalization, and never auto-generates concrete hotels/activities/bookings.
   - **`StartPlanningFromKnownRoute` (`EC-01.1`)**: Bypasses estimate completeness while still enforcing `N >= 1`, `N - 1` transits, no adjacent same-city stops, valid Day-Trips, and `<= 30` legs / `<= 90` days; initializes `initial_target_budget_status = "UNSET"` and `initial_target_budget_minor = None` (never `0`, suppressing variance %), transitioning **set-once** `UNSET -> SET` via `budget.confirm_initial_baseline`.
   - **`ReturnTripToExploring` (`BR-ST04`)**: Projects current `TripPlan` into a mirrored `CandidateRoute` linked by `source_plan_revision_id` without moving existing data to `Needs Review`; re-finalizing an unmodified equivalent route restores the existing plan idempotently, while finalizing a changed route runs Impact Preview, preserves immutable `InitialTargetBaseline`, increments `forecast_revision`, and parks displaced data in `NeedsReviewEntry` without deletion.
5. **Two-Phase `PreviewStructureChange -> ApplyStructureChange` & Data Preservation (`ASR-04`, `BR-04.14`–`BR-04.17`)**:
   - **Phase 1 (`PreviewStructureChange`)**: Pure, non-mutating evaluation returning `base_plan_revision`, `rule_set_version`, RFC 8785 JCS `preview_input_hash`, expiring `preview_token` (`15m` TTL), blocking reasons (`<= 30` legs, `<= 90` days, last-leg deletion, `ACTIVE` started-leg lock, `INSUFFICIENT_TRIP_DURATION` without silent clamping), and full impact diff (shifted legs/transits/boundaries, broken transits carrying user data, 1-to-1 compatible transit reuse slots, orphaned Day-Trips, adjacent same-city merge pairs, visa re-entry warnings, `NeedsReview` candidates, affected `HardBooking` / `ScheduleItem` hooks, and forecast revision flag).
   - **Phase 2 (`ApplyStructureChange`)**: Atomic single-transaction commit validating `base_plan_revision`, `rule_set_version`, token/hash integrity, and explicit user decisions (`hard_booking_actions`, `transit_data_actions`, `day_trip_actions`, `confirm_adjacent_city_merge`, `redistributed_leg_nights`), running transit-first timeline allocation and fail-closed `assert_plan_invariants()` before commit.
6. **Solo Offline Structural Edits & Server `RepreviewRequired` Preservation (`ADR-004`, `ADR-005`)**:
   - Offline on mobile, the pure-TS domain engine (`src/domain/route/`) computes a local `StructureImpactPreview` against local SQLCipher state, applies the optimistic state locally inside one SQLCipher transaction (preserving the pre-image/inverse for rebase), and queues a `plan.structure.apply` command intent carrying `{base_plan_revision, rule_set_version, preview_input_hash, command, decisions}` (client preview tokens are **never** trusted as server proof).
   - On reconnect, the backend independently re-runs `PreviewStructureChange` against authoritative PostgreSQL state and applies **only** if `base_plan_revision`, `rule_set_version`, and recomputed impact hash match. On version drift, expired online preview token, upgraded `rule_set_version`, or changed impact, the server returns **`409 REPREVIEW_REQUIRED`** with fresh server state + fresh server impact preview, performing **zero partial apply**, while the client preserves the user's draft intent in `sync_conflicts` for explicit re-review and resubmit.

---

## 3. PostgreSQL 17 Schema, Migrations (`0005`–`0006`), Acyclic RLS & Rollback

### 3.1. Migration Strategy & `schema_manifest.json`

All new tables are owned by `tp_migrator`, have `REVOKE ALL FROM PUBLIC`, `ENABLE ROW LEVEL SECURITY`, minimal `TO tp_app` grants (`SELECT, INSERT, UPDATE` — **no `DELETE`** on synced aggregates/history), and anchor directly to `public.trips (id, scope_id, owner_account_id)` via composite FK so the PostgreSQL 17 RLS DAG remains strictly acyclic (`child_table -> trips -> trip_memberships -> ∅`, zero `42P17` recursion).

| Migration | Scope & Tables Added | Key Constraints, Indexes & RLS Notes |
| --- | --- | --- |
| **`20261207_0005_r1_1_explore_plan_budget.py`** *(in `R1.1-B2`)* | **Exploring**: `candidate_routes`, `candidate_main_stops`, `candidate_transits`, `candidate_day_trips`, `route_cost_lines`.<br>**Planning**: `trip_plans` (1:1 active plan + `plan_revision`, `rule_set_version`), `trip_legs`, `inter_leg_transits`, `trip_boundary_transits`, `day_trip_destinations`, `needs_review_entries`.<br>**Finance (R1.1 slice)**: `fx_rate_snapshots`, `trip_budget_states` (`initial_target_budget_status: UNSET|SET`, `initial_target_budget_minor BIGINT NULL`, `forecast_revision INT`), `forecast_revision_snapshots`, `budget_estimate_items`.<br>**Sync expansion**: Alter `public.sync_changes` `ck_sync_changes_entity_type` to add `'candidate_route'`, `'trip_plan'`, `'trip_budget'`, `'place'`, `'wishlist_item'`. | • Composite FKs `(trip_id, scope_id, owner_account_id) REFERENCES public.trips(id, scope_id, owner_account_id)` on aggregate roots (`candidate_routes`, `trip_plans`, `trip_budget_states`, `needs_review_entries`).<br>• Monetary minor units strictly `BIGINT`; FX rates `NUMERIC(24, 12) CHECK (rate > 0)`; `currency_registry_version VARCHAR(32) NOT NULL`.<br>• Transit options/segments/waypoints stored as validated versioned JSONB inside `candidate_transits` / `inter_leg_transits` / `trip_boundary_transits` (keeping `N - 1` row-level invariants normalized while avoiding 6-way join overhead per sync snapshot).<br>• Strict check constraints: `MAX_TRIP_LEGS <= 30`, `MAX_TRIP_DAYS <= 90`, `nights >= 0`, `overnight_nights >= 0`, `initial_target_budget_status = 'UNSET' -> initial_target_budget_minor IS NULL`.<br>• Add `20261207_0005` to `schema_manifest.json`. |
| **`20261208_0006_r1_1_places_wishlist_geo.py`** *(in `R1.1-B4`)* | **Places & Wishlist**: `places` (per-account private or provider-sourced snapshot with `display_name`, `native_name`, `city`, `country_code`, `iana_timezone`, `latitude`, `longitude`, optional binary EWKB `location geometry(Point, 4326)`, `source_type`, `source_ref`, `attribution_text`, `is_verified`, `opening_hours_json`, `observed_at_utc`, `expires_at_utc`), `trip_wishlist_items` (composite FK to `trips`, `city_key`, `priority: MUST_GO|BACKUP`, per-leg assignment mapping + `opening_hours_override_json`), and non-PII `map_provider_cache` (server-side TTL cache owned by `tp_migrator`, `SELECT/INSERT/UPDATE/DELETE` to `tp_app` on cache table only — zero account PII). | • PostGIS GiST index `ix_places_location_gist` on `places(location)` (with thin custom `EwkbPointType` `UserDefinedType` + `compare_type` guard in `migrations/env.py` per `ADR-003` §3.5; no `GeoAlchemy2` needed unless multi-geometry queries arise).<br>• `places` RLS enforces `owner_account_id = NULLIF(current_setting('app.account_id', true), '')::uuid` so private `Unverified` user places are strictly invisible across accounts (`BR-03.7`, `AC-03.10`).<br>• `trip_wishlist_items` RLS anchors to `trips` + active `trip_memberships`.<br>• Add `20261208_0006` to `schema_manifest.json`. |

### 3.2. Compatibility & Rollback

- **Expand/Contract Compatibility**: `0005` and `0006` are strictly additive to `0004` (`trips`, `trip_memberships`, `sync_changes`, `entitlement_events`, `sync_watermarks` keep full backward compatibility). Existing `R1.0` `v1` sync clients continue reading `Trip` records cleanly; `R1.1` clients negotiate `protocol_version = 2` (`SUPPORTED_SYNC_PROTOCOL_VERSIONS = frozenset({1, 2})`).
- **Mandatory Migration Reversibility**: Every migration MUST pass 2x `alembic upgrade head -> downgrade <prev> -> upgrade head` (dropping RLS policies before tables) plus `alembic check` zero autogenerate diff against isolated `travel_partner_test` (never touching `travel_partner` dev DB).
- **Safe Rollback**: Rolling back `0006` or `0005` drops only additive R1.1 tables and restores `ck_sync_changes_entity_type` (after verifying zero R1.1 rows or inside pre-release rollback), leaving `R1.0` `accounts`, `account_sessions`, and `trips` intact.

---

## 4. API Contracts, Commands, Errors, Authorization, Concurrency & Sync

### 4.1. Read, Preview & Provider Proxy Endpoints (`/api/v1/*`)

All endpoints require `Authorization: Bearer <jwt>` with verified signed `session_id`/`sid` + `iat`, active `account_sessions` validation, and explicit `R1PolicyAuthorizer` action registration (`trips:read` / `trips:write` / `places:read` / `places:write`):

| Method & Path | `operationId` | Purpose | Status Codes |
| --- | --- | --- | --- |
| `GET /api/v1/trips/{trip_id}/routes` | `listCandidateRoutes` | List owner's `CandidateRoute`s for a Trip (including Anchor flag, validation/completeness status, 4-level cost rollup totals in `base_currency`). | `200`, `401`, `403`, `404`, `503` |
| `GET /api/v1/trips/{trip_id}/routes/comparison` | `compareCandidateRoutes` | Return side-by-side Comparison Matrix vs Anchor (`group_total`, `per_person`, `per_person_per_day`, signed deltas, FX dates, visa/re-entry warnings, completeness flags). | `200`, `401`, `403`, `404`, `503` |
| `GET /api/v1/trips/{trip_id}/plan` | `getTripPlan` | Return active `TripPlan` (`plan_revision`, `TripLeg`s, `N-1` `InterLegTransit`s, `TripBoundaryTransit`s, `DayTripDestination`s, `NeedsReviewEntry`s). | `200`, `401`, `403`, `404`, `503` |
| `GET /api/v1/trips/{trip_id}/budget` | `getTripBudget` | Return Three-View Budget report (`InitialTargetBaseline` [`UNSET`\|`SET`], `CurrentForecast` [`forecast_revision` + `BudgetEstimateItem`s], `ActualSpending` [`0` in R1.1], `EC-07.2` alert state). | `200`, `401`, `403`, `404`, `503` |
| `POST /api/v1/trips/{trip_id}/structure/preview` | `previewStructureChange` | Pure, non-mutating Phase-1 evaluation of any structural command -> returns `StructureImpactPreview` with `base_plan_revision`, `rule_set_version`, `preview_input_hash`, server-signed `preview_token`, `expires_at_utc`, blocking reasons, and required decision prompts. | `200`, `401`, `403`, `404`, `422`, `503` |
| `POST /api/v1/trips/{trip_id}/dates/materialize/preview` | `previewMaterializeTripDates` | Pure Phase-1 preview of `RELATIVE_DAY -> FIXED_LOCAL/FIXED_INSTANT` date materialization (DST gap/fold diagnostics, out-of-range checks, `tzdb_version`, JCS `preview_hash`). | `200`, `401`, `403`, `404`, `422`, `503` |
| `GET /api/v1/trips/{trip_id}/wishlist` | `listTripWishlist` | List Trip Wishlist items (filterable by `city_key`, `leg_id`, `priority`), including resolved `Place` metadata, provenance, and opening-hours overrides. | `200`, `401`, `403`, `404`, `503` |
| `GET /api/v1/places/search` | `searchPlaces` | Proxy debounced place search via `PlaceSearchProvider` (`ADR-008`) + check owner's existing places for exact ID / `100m` duplicate hints; returns `provider_status` + `manual_fallback_available: true`. | `200`, `401`, `403`, `422`, `429`, `503` |
| `POST /api/v1/places/reverse` | `reverseGeocodePlace` | Proxy map-pin reverse geocoding via `PlaceSearchProvider` (`ADR-008`) + `100m` duplicate check against owner's saved places. | `200`, `401`, `403`, `422`, `429`, `503` |
| `POST /api/v1/routing/estimate` | `estimateTransitDuration` | Proxy road/walk duration estimate via `RoutingEstimatorProvider` (`ADR-008`) with automatic deterministic `HAVERSINE_OFFLINE` fallback when provider unavailable or mode is air/ferry/rail. | `200`, `401`, `403`, `422`, `503` |

### 4.2. Single Authoritative Write Path (`POST /api/v1/sync/commands`)

All mutations — online and offline-queued — flow strictly through **`POST /api/v1/sync/commands`** (`ADR-004`) inside one `SqlAlchemyUnitOfWork` acquiring **`SELECT ... FROM public.trips WHERE id = :trip_id FOR UPDATE`** (serializing aggregate-level route, plan, and budget changes cleanly under PostgreSQL 17):

- **Exploring commands**: `route.create`, `route.update_meta`, `route.set_anchor`, `route.stop.insert`, `route.stop.update`, `route.stop.remove`, `route.stop.reorder`, `route.transit.upsert`, `route.day_trip.upsert`, `route.day_trip.remove`, `route.cost_line.upsert`, `route.cost_line.remove`, `route.delete`.
- **Lifecycle & Finalization commands**: `trip.finalize_route` (`FinalizeCandidateRoute`), `trip.start_known_route` (`StartPlanningFromKnownRoute`), `trip.return_to_exploring` (`ReturnTripToExploring`).
- **Planning & Structural commands**: `plan.structure.apply` (carries typed `StructureCommand` + `base_plan_revision`, `rule_set_version`, `preview_input_hash`, optional online `preview_token`, and explicit `StructureChangeDecisions`), `plan.transit.select_option`, `plan.boundary_transit.set`, `plan.dates.materialize`.
- **Budget commands (R1.1 slice)**: `budget.confirm_initial_baseline` (set-once `UNSET -> SET`), `budget.estimate.upsert`.
- **Places & Wishlist commands**: `place.create_manual` (with optional `confirm_duplicate_override: bool` after `100m` soft-duplicate check), `wishlist.upsert`, `wishlist.remove`, `wishlist.override_hours`.

### 4.3. Error Taxonomy, Concurrency, Idempotency & Sync (`v2`)

- **Idempotency (`ADR-004`)**: `UNIQUE(actor_id, operation_id)` with `response_retention_days = 180`, `120`-day max offline operation age (`409 SYNC_OPERATION_EXPIRED`), and RFC 8785 JCS fingerprint binding `(command_type, sync_protocol_version, rule_set_version, payload_json)` -> `409 IDEMPOTENCY_MISMATCH` on divergent reuse, `409 IDEMPOTENCY_IN_PROGRESS` (`Retry-After: 1`) on concurrent duplicate in flight.
- **RFC 9457 Error & Extension Additions (`core/errors.py` `ALLOWED_PROBLEM_EXTENSION_KEYS`)**:
  - Add allowlisted extensions: `rule_set_version`, `current_plan_revision`, `impact_preview`, `blocking_reasons`, `required_decisions`, `duplicate_candidates`, `provider_status`, `retry_after_seconds`.
  - **`409 REPREVIEW_REQUIRED`**: Returned when `plan.structure.apply` or `plan.dates.materialize` fails server revalidation (`STALE_REVISION`, `RULE_SET_UPGRADED`, `TOKEN_EXPIRED`, or `IMPACT_DRIFT`), attaching the fresh authoritative `current_plan_revision` + `impact_preview` so mobile can present a one-screen re-review without losing the user's draft intent.
  - **`409 VERSION_CONFLICT`**: Returned on stale `base_version` for non-structural commands (`route.*`, `budget.*`, `wishlist.*`), attaching `server_version` and `server_snapshot`.
  - **`422 VALIDATION_ERROR`**: Enforces `ConfigDict(extra="forbid")`, strict JSON parsing (rejecting duplicate keys/`NaN`), `INCOMPLETE_ESTIMATE` (with structured `blocking_reasons`), `DECISION_REQUIRED`, `HARD_BOOKING_PROTECTION`, `AMBIGUOUS_LOCAL_TIME` / `NONEXISTENT_LOCAL_TIME`, `EXCEEDS_MAX_LEGS` (`30`), `EXCEEDS_MAX_DAYS` (`90`), and `TRIP_LEG_TO_DAY_TRIP_UNSUPPORTED`.
  - **`503 PROVIDER_UNAVAILABLE`**: Returned on map/geocoding/routing provider outage/circuit-open (never leaking upstream API keys or URLs).
- **Sync Pull & Snapshot (`protocol_version = 2`)**:
  - `GET /api/v1/sync/changes?protocol_version=2` streams commit-safe `xid8` `sync_changes` across all R1.1 entity types alongside `entitlement_events` (`commit_xid < pg_snapshot_xmin(pg_current_snapshot())`).
  - `GET /api/v1/sync/snapshot?protocol_version=2` executes inside one `REPEATABLE READ, READ ONLY` transaction returning consistent `trips`, `candidate_routes`, `trip_plans`, `trip_budgets`, `places`, `wishlist_items`, minimal `tombstones`, and RFC 8785 JCS SHA-256 `checksum_sha256` anchored below `pg_snapshot_xmin`.

---

## 5. Mobile Frontend Architecture, SQLCipher `v1 -> v2`, and UI State Matrix

### 5.1. Independent Frontend Architecture Decisions (`apps/mobile/`)

1. **Pure-TS Hermes-Safe Domain Mirror (`apps/mobile/src/domain/{route,time,money}/`)**:
   - Promote `ROUTE-01`, `TIME-01`, and `MONEY-01` (`BigInt`) into production `src/domain/`, replacing spike `node:crypto` calls with `src/platform/sync/cursor.ts`'s Hermes-safe pure-TS SHA-256/JCS and adding the TypeScript `previewStructureChangeTs()` mirror for offline Solo structural edits.
   - Promote shared JSON fixtures into `contracts/conformance/` (`route-time-conformance-v1.json`, `money-conformance-v1.json`) verified in both backend pytest and mobile Jest CI on every commit.
2. **SQLCipher `SyncStore` Non-Destructive Local Migration (`LOCAL_ACCOUNT_SCHEMA_VERSION: 1 -> 2`)**:
   - Runs atomically inside one `ExpoSqlCipherAdapter.withTransactionAsync` (`BEGIN IMMEDIATE`) when `PRAGMA user_version == 1`:
     - Rebuilds `pending_operations` to accept all R1.1 command types while preserving any existing R1.0 pending rows verbatim.
     - Adds normalized local cache tables (`server_candidate_routes`, `server_trip_plans`, `server_trip_budgets`, `server_places`, `server_wishlist_items`, `local_structure_preimages`, plus corresponding `staging_snapshot_*` tables for atomic `410` snapshot swaps).
     - Upgrades `sync_conflicts` to distinguish `CONFLICT_KIND` (`VERSION_CONFLICT` vs `REPREVIEW_REQUIRED`), storing the fresh server `impact_preview` alongside the preserved local command intent.
   - UI continues reading domain state **strictly from SQLCipher overlay queries** (never duplicating persisted Trip/Route/Plan/Wishlist state in TanStack Query; TanStack Query is strictly for transient `places/search`, `places/reverse`, `routing/estimate`, and online `structure/preview`).
3. **Expo Router Route Tree (`apps/mobile/app/`)**:
   - `trips/[tripId]/explore/index.tsx` — Candidate Routes list + Anchor badge + completeness indicators + "Compare routes" / "Start from known route" actions.
   - `trips/[tripId]/explore/[routeId].tsx` — Route builder (Main Stops incl. 0-night, `N - 1` Candidate Transits, optional Day-Trips, 4-level Cost Lines & FX).
   - `trips/[tripId]/explore/compare.tsx` — Side-by-side Comparison Matrix vs Anchor (Group, Per-Person, Per-Person/Day, Visa/Re-entry warnings) + `FinalizeCandidateRoute` flow.
   - `trips/[tripId]/plan/index.tsx` — Structured Plan overview (`TripLeg` timeline, `N - 1` `InterLegTransit` & `TripBoundaryTransit` cards, attached `DayTripDestination`s, `NeedsReview` banner, Three-View Budget summary card, "Return to Exploring" action).
   - `trips/[tripId]/plan/structure-preview.tsx` — Two-phase `PreviewStructureChange` & `RepreviewRequired` resolution screen (blocking reasons, explicit `HardBooking`/transit/Day-Trip/same-city-merge/duration-redistribution decisions, explicit Confirm & Apply).
   - `trips/[tripId]/plan/transit/[transitId].tsx` — Transit Option comparator (4 mandatory `BR-04.8` criteria + `TransitWaypoint`s + overnight context + online/Haversine duration estimate).
   - `trips/[tripId]/wishlist/index.tsx` — City-filtered & "Expand Day-Trip search" Wishlist (`Must-go` / `Backup`, shared across repeated-city legs, per-leg scheduled status, opening-hours override).
   - `trips/[tripId]/places/add.tsx` — Debounced Place Search (`>= 400ms`, `>= 3` chars) + `100m` soft-duplicate modal + one-tap Manual Place Entry fallback + progressive MapLibre pin picker (`R1.1-B7`).
4. **Layout, Accessibility & Map Degradation Rules**:
   - All new screens MUST use `src/shared/ui/fontLayout.ts` / `ScalablePrimitives.tsx` (`sans-serif`, omitted fixed `lineHeight`, zero column-axis `flexShrink: 1`, `\u200B` soft breaks, `SafeAreaProvider`), English `src/i18n/en.ts` copy, non-color-only status chips (`Conflict` > `Sync failed` > `Pending sync` > `Synced`), and host RNTL mocked `200%` layout tests on `360dp` and `407dp`.
   - Core R1.1 screens (`R1.1-B6`) are **100% list-first**; interactive `@maplibre/maplibre-react-native` v11 + OpenFreeMap tiles land progressively in `R1.1-B7` with graceful offline fallback and visible OSM/OpenFreeMap/Geoapify attribution.

### 5.2. Frontend Screen State Matrix

| Screen / Flow | `loading` | `empty` | `error` | `offline` | `pending sync` / `synced` | `conflict` / `repreview_required` / `degraded` |
| --- | --- | --- | --- | --- | --- | --- |
| **Explore Routes & Comparison Matrix** | Skeleton cards from local SQLCipher | "No candidate routes yet" + CTAs: *Create route* / *I already know my route* (`EC-01.1`) | RFC 9457 error banner + Retry | Full read/edit/compare offline using TS `MONEY-01` rollup (`[OFFLINE]` chip) | Non-color-only badge per route/trip | **`Incomplete estimate`** chip listing exact missing items & blocking standard Finalize; `VERSION_CONFLICT` links to conflict resolver. |
| **Plan Timeline (Legs, Transits, Day-Trips, Budget)** | Local SQLCipher hydration check | Prompt to Finalize a route or use Known-Route shortcut | Typed error banner preserving cached SQLCipher view | Full offline read & structural edit initiation (`0` network calls) | `[...] Pending sync` -> `[OK] Synced` | **`Needs Review`** persistent banner for parked items; **`UNSET`** baseline chip (zero synthetic `%` variance) after `EC-01.1`. |
| **Structural Impact Preview & Apply** | Computing server preview (online) or instant TS preview (offline) | N/A | Blocking reasons list (`<= 30` legs, `<= 90` days, `ACTIVE` started leg, `INSUFFICIENT_TRIP_DURATION`) disabling Apply | Banner: *"Offline preview — server will revalidate on reconnect"* + queues command intent | Queues `plan.structure.apply` with pre-image preserved | **`409 REPREVIEW_REQUIRED`**: opens re-review screen with fresh server impact diff + preserved draft decisions (`Re-apply` or `Discard draft`). |
| **Place Search, Deduplication & Wishlist** | Debounced search spinner (`>= 400ms`) | "No wishlist places for this city" + *Search places* / *Expand Day-Trip search* / *Add manually* | Non-blocking banner + *Add manually* CTA (never blocks flow) | *"Offline — search cached wishlist or add place manually"* (`source_type = MANUAL_USER`, `Unverified` badge) | Optimistic SQLCipher write + badge | **`100m` Duplicate Prompt** (`Use existing` vs `Create new anyway`); **`PROVIDER_UNAVAILABLE`** falls back to manual entry & `HAVERSINE_OFFLINE` duration estimate. |
| **Auth / Lock Guard (All R1.1 Routes)** | Fail-closed `runFailClosedBootstrap()` gate | — | — | Expired offline JWT keeps encrypted SQLCipher readable unless `auth_lock_marker.json` exists | — | Any `LOCKED_REAUTH_REQUIRED` or `401 SESSION_REVOKED` fails closed immediately with zero Route/Plan/Place PII exposed (`ADR-006`). |

---

## 6. Small Implementation Batches, Dependencies, First Vertical Slice & DoR

Work executes strictly at **maximum WIP = 2** in small, reviewable batches (`R1.1-B0` -> `R1.1-B7`):

```mermaid
flowchart LR
  B0["R1.1-B0\nReadiness, MAP-01,\nADR-008 & Plan (THIS)"] --> B1["R1.1-B1\nPromote ROUTE/TIME/MONEY\nKernels & TS Conformance"]
  B1 --> B2["R1.1-B2\nFirst Slice: Backend Explore,\nCompare, Finalize & Budget"]
  B2 --> B3["R1.1-B3\nBackend Structure Preview/Apply,\nDate Materialize & Repreview"]
  B2 --> B4["R1.1-B4\nBackend Places, 100m PostGIS\nDedup & ADR-008 Adapters"]
  B2 --> B5["R1.1-B5\nMobile SQLCipher v2, Sync v2 &\nOffline Repreview Queue"]
  B3 --> B5
  B4 --> B6["R1.1-B6\nMobile Explore, Plan, Preview &\nWishlist UI (List-First)"]
  B5 --> B6
  B6 --> B7["R1.1-B7\nProgressive MapLibre + APK,\nLive Smoke & Spike Cleanup"]
```

### 6.1. Batch Breakdown

| Batch | Dependencies | Scope & Concrete Deliverables | Acceptance Checks Required |
| --- | --- | --- | --- |
| **`R1.1-B0`** *(This Batch — Ready for Sign-Off)* | Accepted `R1.0` (`ab72091`) | Record `R1.0` acceptance + deferrals, complete `MAP-01` discovery + [ADR-008](adr/008-map-geocoding-routing-and-fallback.md), publish `R1.1` plan. | Operational handoff link/anchor check, repo hygiene, technical review approval of `ADR-008` + this plan. |
| **`R1.1-B1`** *(Domain Promotion & Shared Conformance)* | `R1.1-B0` | Promote `ROUTE-01`, `TIME-01`, `MONEY-01` pure kernels into `backend/src/travel_partner/modules/{exploration,itinerary,finance}/domain/` + pure-TS Hermes-safe `apps/mobile/src/domain/{route,time,money}/` (including TS `previewStructureChangeTs()` mirror) + `contracts/conformance/` fixtures. | AST purity (`test_layer_boundaries.py`), 500-sequence route + 1,000-case FX/split property suites, 100% Python <-> TS conformance parity, zero `node:`/`Buffer.` in `apps/mobile/src/`, Android bundle unchanged. |
| **`R1.1-B2`** *(First Vertical Slice — Backend Explore, Compare, Finalize & Budget)* | `R1.1-B1` | Migration `0005` + `schema_manifest.json`, `modules/exploration/` & `modules/finance/` (baseline/forecast slice) & `modules/itinerary/` read/finalize handlers, `route.*` + `trip.finalize_route` + `trip.start_known_route` + `trip.return_to_exploring` + `budget.*` commands on `POST /api/v1/sync/commands`, `GET /routes`, `/routes/comparison`, `/plan`, `/budget`, `v2` sync changes/snapshot, OpenAPI + TS contract sync. | Postgres 17 integration suite (`0005` 2x reversibility, `tp_app` acyclic RLS isolation, anti-bypass, `N-1` + `EC-01.1` `UNSET -> SET` + `ReturnTripToExploring` idempotency, `xid8` `v2` pull/snapshot JCS checksum), Ruff, Linux+Windows `mypy`, zero OpenAPI/TS drift. |
| **`R1.1-B3`** *(Backend Structural Preview/Apply, `TIME-01` Materialization & `RepreviewRequired`)* | `R1.1-B2` | `POST /structure/preview`, `POST /dates/materialize/preview`, `plan.structure.apply` (all structural commands + Day-Trip promotion + adjacent same-city merge + `HardBooking`/`NeedsReview` protection + `ACTIVE` started-leg lock), `plan.transit.select_option`, `plan.boundary_transit.set`, `plan.dates.materialize`, RFC 9457 extension allowlist updates. | API + Postgres 17 concurrency tests covering online token expiry, `rule_set_version` upgrade, concurrent edit `409 REPREVIEW_REQUIRED` with zero partial apply, `SELECT ... FOR UPDATE` serialization, DST `AMBIGUOUS`/`NONEXISTENT` gating, and `<= 30` legs / `<= 90` days caps. |
| **`R1.1-B4`** *(Backend Places, 100m PostGIS Dedup & `ADR-008` Adapters)* | `R1.1-B2` | Migration `0006` (`places` EWKB `geometry(Point, 4326)` + GiST index, `trip_wishlist_items`, `map_provider_cache`), `modules/places/` (`Geoapify`, `Photon`/`Nominatim` dev, `OpenRouteService` optional, `HaversineRoutingEstimator`, `Disabled`, circuit breaker, cache, provenance, metrics), `places/search`, `places/reverse`, `routing/estimate`, `wishlist`, `place.create_manual`, `wishlist.*`. | Postgres 17 PostGIS `ST_DWithin(100m)` + Vietnamese diacritic-insensitive dedup + `tp_app` private `Unverified` isolation tests, mocked provider `429`/`5xx`/timeout circuit-breaker & fallback tests, AST boundary check, OpenAPI/TS sync. |
| **`R1.1-B5`** *(Mobile SQLCipher `v1 -> v2`, Sync Engine `v2` & Offline `RepreviewRequired` Queue)* | `R1.1-B2`, `R1.1-B3` | Non-destructive `SyncStore` migration `1 -> 2` (`pending_operations` expansion + local R1.1 tables + `local_structure_preimages`), `SyncCoordinator` `v2` pull/snapshot/push, offline local `previewStructureChangeTs()` + optimistic apply + `409 REPREVIEW_REQUIRED` draft preservation & rebase. | Real on-disk SQLite 3 Jest fault suite (`1 -> 2` upgrade preserving R1.0 pending ops, OS `SIGKILL` WAL recovery, offline structural edit -> token expiry / rule-set bump / server drift -> `409 REPREVIEW_REQUIRED` preserving draft, `410` snapshot JCS swap). |
| **`R1.1-B6`** *(Mobile Explore, Plan, Structural Preview & Wishlist UI — List-First)* | `R1.1-B4`, `R1.1-B5` | All native English R1.1 screens (`Explore`, `Route Editor`, `Comparison Matrix`, `Plan Timeline`, `Structural Impact Preview / RepreviewRequired`, `Transit Comparator`, `Wishlist`, `Place Search + Manual Fallback + 100m Duplicate Modal`) with `fontLayout.ts` & `i18n/en.ts`. | RNTL interaction suites (0 `act(...)` warnings), all state-matrix states verified, mocked `200%` layout invariants on `360dp` and `407dp`, `tsc --noEmit`, clean Android Hermes bundle export. |
| **`R1.1-B7`** *(Progressive MapLibre + Native APK Verification, Live Smoke & Spike Cleanup)* | `R1.1-B6` | Integrate `@maplibre/maplibre-react-native` v11 + OpenFreeMap Liberty style (degrading cleanly offline to list-first), rebuild production Android APK (`build-r1-android-apk.mjs`), physical Android verification (SQLCipher coexistence, `FLAG_SECURE`, live font-scale `ReactHost.reload`, offline Explore -> Finalize -> Structural Edit -> `RepreviewRequired` -> Manual Place E2E), optional live Geoapify free-tier smoke, and retire `spike_route_time_01` (retaining `spike_money_01` R1.3 ledger & backend `spike_offsec_doc_00` until `R1.3`). | Physical Android E2E evidence (`r1-1-explore-and-plan-evidence.md`), `0` logcat/disk secret leaks, clean post-retirement backend/mobile suites, `R1.1` sign-off. |

### 6.2. Concrete First Vertical Slice (`R1.1-B1` -> `R1.1-B2` -> Thin `B5`/`B6` Slice)

To deliver user-visible end-to-end value earliest without Big-Bang integration:
1. Promote the pure `ROUTE-01` / `TIME-01` / `MONEY-01` domain kernels & shared conformance fixtures (`R1.1-B1`).
2. Land Migration `0005` + backend Exploring, 4-level cost rollup, Comparison Matrix, and Finalization (`FinalizeCandidateRoute` + `StartPlanningFromKnownRoute` + `ReturnTripToExploring`) with `v2` sync (`R1.1-B2`).
3. Immediately prove end-to-end on real PostgreSQL 17 + SQLCipher: **Create multi-stop `CandidateRoute` (`N` stops + `N - 1` transits + 0-night stop + Day-Trip + 4-level estimates) -> Compare vs Anchor -> Finalize (`EXPLORING -> PLANNING`) -> Inspect immutable `InitialTargetBaseline` + `CurrentForecast` + `TripLeg`s + `InterLegTransit`s offline and converged**, then layer structural Preview/Apply (`B3`), Places/Wishlist (`B4`), full offline `RepreviewRequired` + UI (`B5`/`B6`), and MapLibre (`B7`).

### 6.3. `R1.1` Definition of Ready (`DoR`) Checklist

- [x] **`R1.0` Accepted Baseline Recorded**: `ab72091` accepted across physical Android E2E, live 10/10 Supabase Auth, and post-retirement tests; carried-forward deferrals documented with target gates.
- [x] **`MAP-01` Completed Within 1-Day Timebox**: Live Vietnam + international probes (`13/13` forward, `2/2` reverse, `3/3` OSRM routes, OpenFreeMap style) and licensing/caching/cost comparison documented in [map-01-evidence.md](spikes/map-01-evidence.md) with `$0` spend.
- [x] **`ADR-008` Authored**: [008-map-geocoding-routing-and-fallback.md](adr/008-map-geocoding-routing-and-fallback.md) proposes adapter ports, Geoapify + zero-key dev + Haversine/manual fallback, and progressive MapLibre + OpenFreeMap.
- [x] **All Six Core `R1.1` Domain Invariants Locked**: `N -> N - 1`, 0-night/Day-Trip/Waypoint distinctions, Estimate vs Booking/Actual separation, Finalization baseline/forecast semantics, Two-Phase Preview/Apply data preservation, and Solo offline `RepreviewRequired` draft preservation.
- [ ] **Owner / Reviewer Sign-Off on `ADR-008` and This `R1.1` Plan** *(required gate before starting `R1.1-B1` production code)*.

### 6.4. Genuine Unresolved Decisions Requiring Owner Confirmation Before `R1.1-B1` / `R1.1-B4`

1. **Geoapify Free-Tier Account vs. Zero-Key Dev-Only in Staging (`R1.1-B4` / `R1.1-B7`)**: Confirm whether you want to register a free-tier **Geoapify** key (`3,000 credits/day`, no credit card) when we reach `R1.1-B4` for live staging geocoding/routing smoke, or run `R1.1` staging strictly with zero-key `Photon`/`Nominatim` + `Haversine` + Manual Fallback until later. *(Does not block `R1.1-B1`–`R1.1-B3`.)*
2. **Interactive Map Timing (`R1.1-B7` vs. `R1.2`)**: Confirm whether progressive **`@maplibre/maplibre-react-native` v11 + OpenFreeMap** interactive map pins should ship inside `R1.1-B7` (adding a fresh native Android APK build & physical device test for MapLibre + SQLCipher coexistence) or remain deferred to `R1.2` so `R1.1` ships faster as list-first + coordinate/pin metadata. *(Does not block `R1.1-B1`–`R1.1-B6`.)*
