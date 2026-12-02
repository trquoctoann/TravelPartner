# Sprint 0 Spike Plan: `ROUTE-01` and `TIME-01`

| Attribute | Value |
| --- | --- |
| Sprint / Gate | Sprint 0 — Gate A Technical Discovery (Max WIP: 2) |
| Active Spikes | `ROUTE-01` (P0, timebox 1.0 day) & `TIME-01` (P0, timebox 0.5 day) |
| Baseline | `BASE-READY` (`a384cc6`) + `AUTH-01` / `DATA-01` (`bdd1e3d`, [ADR-003](../adr/003-postgres-rls-and-data-access.md)) + `SYNC-01` (`383c111`, [ADR-004](../adr/004-sync-protocol-and-offline-engine.md)) locally verified; `ARCH-01` partial pending physical-device validation |
| Target ADR | Working draft toward `engineering/adr/005-route-time-and-money-invariants.md` (`ADR-005` will be finalized only after `MONEY-01` also passes) |
| Out of Scope | `MONEY-01` (queued next), `ARCH-01` physical-device closure / `OFFSEC-01` / `DOC-00` (hardware-gated), production `R1.0` / `R1.1` features, production database schema or `contracts/openapi.json` edits, new runtime or lockfile dependencies, declaring `GATE-A-PASSED` |

## 1. Runtime & Toolchain Audit (`2026-12-02 14:51 +07:00`)

Before implementing `ROUTE-01` and `TIME-01`, the local Python and JavaScript timezone runtimes were inspected directly:

| Runtime Component | Observed Host State | Relevance to `ROUTE-01` / `TIME-01` |
| --- | --- | --- |
| Python 3.14.3 stdlib `zoneinfo` + `tzdata` | `598` IANA time zones available; `tzdata==2026.6` (`IANA_VERSION = "2026f"`) installed in `backend/.venv` | Authoritative server temporal resolution, DST gap/fold probing, and explicit `tzdb_version` tracking without adding dependencies. |
| Node.js `v21.4.0` + ICU `74.1` (`Intl.DateTimeFormat`) | Built-in IANA zone formatting and offset resolution (`America/New_York`, `Pacific/Pago_Pago`, `Pacific/Kiritimati`, etc.) | Enables cross-language conformance tests proving Python and TypeScript preview engines agree on shared versioned fixtures. |
| Test isolation & dependency budget | `backend/uv.lock`, `apps/mobile/pnpm-lock.yaml`, `contracts/openapi.json`, and Android Metro/Hermes bundle (`app/` + `src/`) remain untouched | Pure domain prototypes and seeded property-based tests run without modifying production schemas or runtime bundles. |

## 2. Spike Questions

### `ROUTE-01` (Timebox: 1.0 Day — Route Structure, Continuity & Hard Booking Protection)

1. **`N-1` transit invariant across both `CandidateRoute` (`Exploring`) and `TripPlan` (`Planning` / `Active`)**:
   - How do we guarantee that for `N >= 1` ordered Main Stops / `TripLeg`s there are always exactly `N - 1` active `CandidateTransit` / `InterLegTransit` blocks linking consecutive pairs `(i, i + 1)` (with `0` inter-leg transits when `N = 1`)?
   - How are `TripBoundaryTransit` blocks (start boundary to first leg, last leg to end boundary when locations differ) separated cleanly from the `N - 1` internal transit invariant?
2. **Strict entity taxonomy (no flat place list)**:
   - How does the domain distinguish:
     - **Main Stop / `TripLeg`** (including valid **0-night Main Stops** with an independent visit purpose and onward travel, e.g., `Tokyo -> Kamakura (0 nights) -> Kyoto`, and **non-adjacent repeated cities**, e.g., `Tokyo -> Kyoto -> Tokyo`, while rejecting/requiring merge for **adjacent same-city Main Stops** such as a hotel change within one continuous city stay),
     - **Day-Trip (`CandidateDayTrip` / `DayTripDestination`)** (0 independent lodging nights, mandatory round-trip attachment to a single base stop/leg, excluded from `N - 1` inter-leg transit count),
     - **Transit Waypoint (`TransitWaypoint`)** (intermediate transfer or airport-hotel layover inside a Transit block, e.g., `Bangkok -> Paris` via `Doha`, never creating a Main Stop or `TripLeg`), and
     - **Overnight Transit (`ON_TRANSPORT` vs `TRANSIT_LODGING`)** (serves as the primary night context without creating duplicate destination lodging nights; explicit user-opted overlapping hotel rooms do not inflate trip night count)?
3. **Completeness gate vs Known-Route Shortcut (`EC-01.1`) and lineage preservation**:
   - How does normal `FinalizeCandidateRoute` enforce completeness (at least 1 Main Stop, exact day budget contexts `1..total_days` with no double-counting on transition days, total night contexts equal to `total_days - 1`, boundary locations, valid Day-Trip base, and minimum transit estimates) while `StartPlanningFromKnownRoute` bypasses budget/estimate completeness, sets initial target budget to `UNSET` (never `0`), preserves `UNSPECIFIED` transits without breaking `N - 1`, and preserves `PlanRevision` lineage for idempotent `Planning -> Exploring -> Planning` round-trips?
   - Does finalization preserve all `TransitOption`, `TransitSegment`, `TransitWaypoint`, overnight context, and Day-Trip-to-base-leg relationships without creating duplicate or fake legs?
4. **Two-phase structural edits (`PreviewStructureChange` -> `ApplyStructureChange`), Impact Preview, and `HardBooking` protection**:
   - Does `PreviewStructureChange` execute as a strictly pure, non-mutating function returning a deterministic RFC 8785 JCS `preview_input_hash`, `preview_token`, `base_plan_revision`, `rule_set_version`, expiry, and complete cross-entity impact report (legs, transits, boundaries, Day-Trips, `HardBooking`s, `Flexible`/`Pinned` schedule items, country re-entry visa warnings, checklist/reminder impacts, budget forecast revision flag, and blocking decisions)?
   - Does `ApplyStructureChange` enforce atomic copy-on-write application, reject stale revisions / expired tokens / upgraded rule sets / drifted impact hashes with `RepreviewRequired`, enforce pet-project caps (`<= 30` legs, `<= 90` days), enforce `ACTIVE`-state immutability on started/past legs (`BR-ST10`), refuse removing the last remaining leg, require explicit merge when removing/reordering makes two same-city legs adjacent, split a base leg cleanly on mid-stay `PromoteDayTripToTripLeg` (`Tokyo -> Nikko -> Tokyo`) moving activities without duplication, and **never** silently alter, shift, or delete a `HardBooking` (including under `ApplyScheduleProposal` and `FullDaySwap`)?
   - Is `TripLeg -> DayTrip` demotion explicitly rejected in baseline (requiring a BA Decision Log entry before support)?

### `TIME-01` (Timebox: 0.5 Day — Temporal Types, DST, Date-Line, Device Zone & Materialization)

1. **Three scheduling time bases (plus calendar-only, recurring local, and UTC audit types)**:
   - How are `FIXED_INSTANT` (UTC instant + IANA zone + original local wall time + offset + `tzdb_version`), `FIXED_LOCAL` (local date/time + IANA zone + disambiguation/`fold` + `offset_at_confirmation` + `tzdb_version` -> derived UTC instant), and `RELATIVE_DAY` (`day_index` + optional local wall time + leg/IANA zone -> **no fabricated UTC instant**) represented cleanly with zero ambiguity?
2. **DST gaps (`NONEXISTENT_LOCAL_TIME`) and folds (`AMBIGUOUS_LOCAL_TIME`)**:
   - Can pure stdlib `zoneinfo` (and TypeScript `Intl.DateTimeFormat` on shared conformance fixtures) detect every spring-forward skipped local time (`NONEXISTENT_LOCAL_TIME`) and fall-back repeated local time (`AMBIGUOUS_LOCAL_TIME`) across Northern Hemisphere, Southern Hemisphere, half-hour (`Australia/Lord_Howe`), and 45-minute (`Pacific/Chatham`) zones without silently guessing?
   - How do explicit user/policy resolutions (`REJECT`, `EARLIER` `fold=0`, `LATER` `fold=1`, and explicit `SHIFT_FORWARD` post-gap resolution) behave deterministically?
3. **International Date Line crossings & overnight continuity**:
   - For flights/transits crossing the date line (e.g., `Pacific/Auckland -> Pacific/Pago_Pago` arriving on the previous local calendar date `(-1 day)`, or `Pacific/Honolulu -> Asia/Tokyo` arriving `(+1 day)`), does the domain validate positive elapsed UTC duration, sort strictly by UTC instant, and emit exact local calendar-day delta labels without false invalid-date errors?
   - Do local activities crossing `00:00` remain valid continuous spans across midnight?
4. **Device timezone invariance & trip lifecycle boundaries**:
   - When the user's device timezone changes arbitrarily (from `Pacific/Pago_Pago` `UTC-11` through `UTC` and `Asia/Ho_Chi_Minh` `UTC+7` to `Pacific/Kiritimati` `UTC+14`), do event local display times, chronological timeline order, reminder UTC fire instants, and `Trip` boundary activation (`Planning -> Active`, e.g., Bangkok `20:00 +07:00`) remain 100% invariant?
5. **Two-phase date materialization preview (`RELATIVE_DAY` -> real dates) & `tzdb_version` change audit**:
   - Does `preview_materialize_trip_dates` inspect all `RELATIVE_DAY` items non-destructively, surface exact `AMBIGUOUS_LOCAL_TIME` / `NONEXISTENT_LOCAL_TIME` diagnostics and `HardBooking` conflicts when dates/timezones shift, and require explicit resolutions before `apply_materialize_trip_dates` commits with recorded `tzdb_version`?
   - When `tzdb_version` updates (e.g., a jurisdiction changes or abolishes DST), does `audit_tzdb_upgrade` identify affected `FIXED_LOCAL` items whose derived UTC reminder instants shifted and produce audit/reschedule records **without** silently rewriting user-confirmed local wall times, while preserving `FIXED_INSTANT` UTC instants and flagging display-time drift?

## 3. Minimal Prototype Scope and Isolation Boundary

All spike artifacts remain strictly isolated from production runtime modules, production migrations, and `contracts/openapi.json`:

- **Backend isolated prototype & test suite (`backend/tests/unit/spike_route_time_01/`)**:
  - `route_prototype.py`: Pure Python 3.14 domain kernel for `CandidateRoute`, `TripPlan`, `FinalizeCandidateRoute`, `StartPlanningFromKnownRoute`, `PreviewStructureChange`, `ApplyStructureChange`, `PromoteDayTripToTripLeg`, `ApplyScheduleProposal`, and `FullDaySwap` (zero FastAPI, SQLAlchemy, or provider SDK imports).
  - `time_prototype.py`: Pure Python 3.14 temporal kernel for `FIXED_INSTANT`, `FIXED_LOCAL`, `RELATIVE_DAY`, `CalendarDateOnly`, `RecurringLocalRule`, `SystemAuditInstant`, DST gap/fold detection, date-line & midnight transit evaluation, device-zone invariance, two-phase date materialization preview/apply, and `tzdb_version` upgrade audit.
  - `conformance_vectors_v1.json`: Versioned cross-language golden conformance fixture covering both `ROUTE-01` (including RFC 8785 JCS `preview_input_hash`) and `TIME-01` (DST gaps/folds, date-line deltas, device-zone invariance, and materialization).
  - `test_route_01.py` & `test_time_01.py`: Unit, edge-case, architecture-purity, cross-language vector, and seeded randomized property-based test suites (`500+` multi-step route mutation sequences and broad IANA timezone DST/round-trip sweeps).
- **Mobile isolated conformance prototype (`apps/mobile/tests/spike_route_time_01/`)**:
  - `routeTimePreview.ts`: Pure TypeScript local preview/temporal rules implementing the shared rule spec (`Intl.DateTimeFormat` IANA resolution + RFC 8785 JCS hash + `N-1` / `HardBooking` / DST diagnostics) — zero new npm packages and excluded from the Android Metro/Hermes bundle (`app/` + `src/` only).
  - `routeTimeConformance.test.ts`: Jest conformance suite executing the exact same `conformance_vectors_v1.json` fixtures against TypeScript and asserting 100% parity with Python outputs.

## 4. Acceptance Criteria

| ID | Criterion | Verification Method |
| --- | --- | --- |
| `AC-RT-01` | `CandidateRoute` and `TripPlan` maintain `len(transits) == len(stops) - 1` (`N >= 1`), pairwise adjacency, separate `TripBoundaryTransit`, valid 0-night Main Stops, valid non-adjacent repeated cities, rejected adjacent same-city Main Stops, and zero fake legs/transits for Day-Trips or Transit Waypoints. | `backend/tests/unit/spike_route_time_01/test_route_01.py` |
| `AC-RT-02` | Normal `FinalizeCandidateRoute` enforces completeness (days/nights allocation, boundary locations, Day-Trip base, minimum estimates, country re-entry warnings) and preserves options/segments/waypoints/overnight contexts; `StartPlanningFromKnownRoute` (`EC-01.1`) allows incomplete estimates, sets initial budget `UNSET` (never `0`), preserves `N-1` + `UNSPECIFIED` transits, and supports idempotent `Planning -> Exploring -> Planning` lineage round-trips. | `test_route_01.py` |
| `AC-RT-03` | `PreviewStructureChange` is strictly non-mutating and deterministic (`preview_input_hash`, `preview_token`, expiry, `rule_set_version`); `ApplyStructureChange` enforces atomic copy-on-write, rejects stale revision / expired token / rule upgrade with `RepreviewRequired`, enforces `<= 30` legs and `<= 90` days, blocks started/past mutations in `ACTIVE` state, blocks removing the last leg, splits base leg on mid-stay `PromoteDayTripToTripLeg` without duplicating activities, and rejects unsupported `TripLeg -> DayTrip` demotion. | `test_route_01.py` |
| `AC-RT-04` | `HardBooking` protection holds under every structural edit (`InsertTripLeg`, `RemoveTripLeg`, `MoveTripLeg`, `RemoveDayTrip`, `PromoteDayTripToTripLeg`), `ApplyScheduleProposal`, and `FullDaySwap`: zero silent move, reschedule, or deletion; explicit user disposition (`REATTACH_IF_VALID` / `KEEP_IN_NEEDS_REVIEW` / `CANCEL_OPERATION`) is mandatory when affected. | `test_route_01.py` |
| `AC-RT-05` | Seeded randomized property-based route suite (`>= 500` multi-step command sequences) proves all route invariants and `HardBooking` safety hold after every accepted or rejected transition. | `test_route_01.py` |
| `AC-RT-06` | `TIME-01` distinguishes `FIXED_INSTANT`, `FIXED_LOCAL`, and `RELATIVE_DAY` (plus `CalendarDateOnly`, `RecurringLocalRule`, `SystemAuditInstant`); `RELATIVE_DAY` never produces a fabricated UTC instant before materialization. | `backend/tests/unit/spike_route_time_01/test_time_01.py` |
| `AC-RT-07` | Exact DST probing classifies `AMBIGUOUS_LOCAL_TIME` (fall-back fold `0`/`1`) and `NONEXISTENT_LOCAL_TIME` (spring-forward gap) across Northern/Southern Hemisphere and non-whole-hour zones (`America/New_York`, `Europe/Paris`, `Australia/Sydney`, `Australia/Lord_Howe`, `Pacific/Chatham`), defaulting to `REJECT` with structured diagnostics and honoring explicit user resolution policies. | `test_time_01.py` |
| `AC-RT-08` | Date-line crossings (`(-1 day)` and `(+1 day)`), midnight-crossing activities, and arbitrary device timezone changes (`UTC-11` to `UTC+14`) preserve exact event local display times, UTC elapsed durations, chronological order, reminder fire instants, and `Trip` boundary activation state. | `test_time_01.py` |
| `AC-RT-09` | Two-phase `preview_materialize_trip_dates` -> `apply_materialize_trip_dates` previews DST diagnostics and `HardBooking` conflicts without mutation, persists `tzdb_version`, and `audit_tzdb_upgrade` flags affected `FIXED_LOCAL` reminder UTC shifts without mutating stored local wall times; randomized timezone property tests verify round-trip and DST classification invariants. | `test_time_01.py` |
| `AC-RT-10` | Python and TypeScript implementations pass 100% of shared `conformance_vectors_v1.json`; backend (`ruff`, `mypy linux+win32`, `pytest -m "not integration"`, `export_openapi --check`, `check_repo_hygiene`) and mobile (`typecheck`, `check:api-drift`, `pnpm test`, `check:bundle:android`) CI checks remain green with zero production bundle or contract pollution. | `test_route_01.py`, `test_time_01.py`, `apps/mobile/tests/spike_route_time_01/routeTimeConformance.test.ts` |

## 5. Verification Plan

1. **Stage 1 (Plan)**: Commit `engineering/spikes/route-01-time-01-plan.md` after running `pytest backend/tests/unit/test_operational_handoff.py` and `backend/scripts/check_repo_hygiene.py`.
2. **Stage 2 (Isolated Prototypes & Tests)**:
   - Backend: `ruff check`, `ruff format --check`, `mypy --platform linux` & `mypy --platform win32`, `pytest -m "not integration" -v`, `export_openapi.py --check`.
   - Mobile: `corepack pnpm --dir apps/mobile run typecheck`, `check:api-drift`, `test`, and `check:bundle:android` (confirming isolated spike files remain excluded from the Android Metro/Hermes bundle).
   - Pure domain boundary check: verify `route_prototype.py` and `time_prototype.py` import zero web/DB/cloud SDK frameworks (`fastapi`, `sqlalchemy`, `pydantic_settings`, `psycopg`, `boto3`).
3. **Stage 3 (Evidence & Draft `ADR-005`)**:
   - Record all reproducible outputs and caveats in `engineering/spikes/route-01-time-01-evidence.md`.
   - Create a clearly marked **Draft / Partial** `engineering/adr/005-route-time-and-money-invariants.md` capturing `ROUTE-01` and `TIME-01` decisions while leaving `MONEY-01` explicitly pending prior to finalization.
   - Re-verify `test_operational_handoff.py` and `check_repo_hygiene.py`, commit cleanly, and push to `origin/main`.
