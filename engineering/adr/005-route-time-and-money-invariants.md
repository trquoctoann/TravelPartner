# ADR-005: Route Continuity, Temporal Semantics, and Money Invariants (`ROUTE-01`, `TIME-01`, `MONEY-01`)

| Attribute | Value |
| --- | --- |
| Date / Version | `2026-12-02` / `v0.5 (Draft — Partial)` |
| Status | **Draft / Partial (`TIME-01` locally accepted; `ROUTE-01` hardened & ready for re-review; pending `MONEY-01` before finalization)** |
| Owners | Backend + Mobile + Technical Architect |
| Spikes / Evidence | `ROUTE-01`, `TIME-01` — [ROUTE-01 & TIME-01 Evidence Report](../spikes/route-01-time-01-evidence.md), [Spike Plan](../spikes/route-01-time-01-plan.md); **`MONEY-01` pending** |
| Related | [ADR-003](003-postgres-rls-and-data-access.md), [ADR-004](004-sync-protocol-and-offline-engine.md), `R1.1 Explore & Plan`, `R1.2 Execute Solo`, `R1.3 Vault/Money/Reminder` |

> [!IMPORTANT]
> This ADR records verified findings for **`ROUTE-01`** (Section 2) and **`TIME-01`** (Section 3). **Section 4 (`MONEY-01`) is intentionally incomplete and must be completed and verified before finalizing or accepting `ADR-005`.**

## 1. Context and Decision Drivers

TravelPartner's R1 Solo planning and execution engine requires domain invariants enforced strictly inside pure domain modules (independent of FastAPI, SQLAlchemy, UI state, or external providers) and mirrored deterministically on mobile TypeScript for offline optimistic previews (`ADR-004`):

- **Structural route integrity (`ROUTE-01`)**: Multi-stop trips are transactional aggregates — never flat lists of places. Structural mutations must maintain exact `N - 1` inter-leg transit continuity, distinguish Main Stops (including 0-night stops), Day-Trips, Transit Waypoints, and overnight transits, enforce a strict two-phase `Preview -> Apply` contract, and never silently mutate or delete `HardBooking`s.
- **Multi-timezone temporal accuracy (`TIME-01`)**: International itineraries span DST boundaries, half-hour/quarter-hour offsets, International Date Line crossings, pre-dated `Day 1..N` drafts, changing device timezones, and future IANA `tzdb` updates. Using a single UTC timestamp column for every item causes silent schedule drift and broken reminders.
- **Cross-language conformance without shared runtime code**: Backend Python 3.14 is authoritative, while mobile TypeScript executes optimistic local previews offline (`ADR-004`). Both sides implement the same versioned rule specification and verify parity against shared versioned JSON conformance fixtures (`conformance_vectors_v1.json`) rather than embedding a shared runtime VM.
- **Monetary precision & budget integrity (`MONEY-01`)**: Deferred to the next Sprint 0 spike (`Section 4`).

## 2. Decision — `ROUTE-01`: Route Aggregate, `N-1` Continuity, and Two-Phase Structural Preview

### 2.1. Canonical Entity Taxonomy & Continuity Invariants

1. **Exact `N - 1` Transit Invariant (Both `CandidateRoute` and `TripPlan`)**:
   - Every valid route contains `N >= 1` ordered Main Stops (`CandidateMainStop` in `Exploring`; `TripLeg` in `Planning`/`Active`) and **exactly `N - 1`** active internal transit blocks (`CandidateTransit` / `InterLegTransit`) linking consecutive pairs `(i, i + 1)`. When `N = 1`, internal transit count is `0`.
   - **Boundary transits are separate**: `TripBoundaryTransit` (`START`: start boundary -> first leg; `END`: last leg -> end boundary, created only when locations differ) lives outside the `N - 1` internal transit invariant while following the same booking, `HardBooking`, and impact-preview rules.
2. **Strict Distinction Between Main Stop, Day-Trip, Waypoint, and Overnight Transit**:
   - **Main Stop / `TripLeg`**: Primary destination anchor in the ordered sequence. May have `nights == 0` (`requires_lodging == False`) when the traveler visits intentionally en route onward (`Tokyo -> Kamakura (0 nights) -> Kyoto`) or takes a 1-day trip (`Bangkok (0 nights)`). **Non-adjacent repeated cities** (`Tokyo -> Kyoto -> Tokyo`) remain separate ordered stops/legs; **adjacent same-city Main Stops** are forbidden and require explicit merge (hotel switches within one continuous stay belong to multiple lodging entries under one `TripLeg`).
   - **Day-Trip (`CandidateDayTrip` / `DayTripDestination`)**: Always has `0` independent lodging nights, attaches to exactly one base stop/leg for round-trip travel, and **never** creates a `TripLeg` or increments `N - 1` inter-leg transits. Scheduled Day-Trips must fall within their base leg's days and return prior to any departing `InterLegTransit` on that day.
   - **Transit Waypoint (`TransitWaypoint`)**: Lives strictly inside a `TransitSegment` / `TransitOption` (including airport transit-hotel layovers such as `Bangkok -> Paris` via `Doha`) and **never** creates a Main Stop or `TripLeg`.
   - **Overnight Transit (`ON_TRANSPORT` | `TRANSIT_LODGING`)**: Counts as a primary night context (`overnight_nights >= 1`) toward `total_days - 1` without creating duplicate destination lodging; optional user-entered overlapping hotel rooms (`overlap_lodging_minor`) are costed separately without inflating trip nights.
3. **Completeness Gate vs. Known-Route Shortcut (`EC-01.1`) and Lineage Recovery**:
   - **Standard `FinalizeCandidateRoute`**: Enforces both structural invariants AND completeness (start/end boundaries, exact 1:1 primary day budget contexts for `1..total_days` with zero double-counting, `sum(stop.nights) + sum(transit.overnight_nights) == total_days - 1`, stop estimates, and non-main-ticket transit estimates). Incomplete routes stay `INCOMPLETE_ESTIMATE` and cannot be ranked or finalized via the standard comparison flow.
   - **Known-Route Shortcut (`StartPlanningFromKnownRoute`)**: Bypasses budget/estimate completeness while **still** enforcing `N >= 1`, `N - 1` transits, no adjacent same-city stops, valid Day-Trip bases, and pet-project caps. Sets `initial_target_budget_status = "UNSET"` and `initial_target_budget_minor = None` (never `0`) and preserves `UNSPECIFIED` transits cleanly.
   - **Lineage & Re-finalization (`BR-ST04`)**: Returning `Planning -> Exploring` projects the active plan into a read-only `CandidateRoute` linked by `source_plan_revision_id` without moving existing bookings to `Needs Review`. Re-finalizing restores the existing plan idempotently **only** on complete semantic equivalence against the projected route (stops, transits, options, estimates, Day-Trips, boundaries, traveler count, total days, and day budget contexts); any edit creates a new finalized revision preserving the immutable `initial_target_budget_minor`, incrementing `forecast_revision`, and moving displaced bookings into `NEEDS_REVIEW` without deletion.
   - **Country Re-entry Warnings**: Re-entry detection runs strictly across destination stops/legs (`JP -> KR -> JP` -> warns on `JP` while keeping `distinct_countries = ("JP", "KR")`), excluding round-trip start/end home boundaries so standard round-trips (`VN -> JP -> VN`) do not trigger false-positive re-entry warnings.

### 2.2. Two-Phase `PreviewStructureChange` -> `ApplyStructureChange` & `HardBooking` Protection

1. **Pure Non-Mutating Preview (`Phase 1`)**:
   - Implemented over immutable value objects (`@dataclass(frozen=True)` + tuples), making mutation during preview structurally impossible.
   - Computes deterministic RFC 8785 JCS `preview_input_hash`, `preview_token`, `base_plan_revision`, `rule_set_version`, `expires_at_utc`, and full impact inventory (blocking reasons, affected `HardBooking`s and soft `Booking`s, broken transits carrying user data, orphaned Day-Trips, unscheduled `Flexible`/`Pinned` items, Red Conflict items, adjacent same-city merge pairs, changed boundaries, visa re-entry warnings, and budget forecast revision flag).
2. **Atomic Copy-on-Write Apply (`Phase 2`)**:
   - Re-checks `base_plan_revision`, `rule_set_version`, token expiry, and recomputed `preview_input_hash` + `preview_token`; any drift fails closed with `RepreviewRequiredError` (matching `ADR-004` offline structural command revalidation).
   - Enforces pet-project bounds (`<= 30` legs, `<= 90` days), blocks removing the last remaining leg, blocks structural edits touching started legs or legs whose incoming transit has started in `ACTIVE` state (`BR-ST10`), requires explicit merge confirmation when removing/reordering leaves adjacent same-city legs (including merged-away leg bookings and replaced boundary transits in preview and allowing `REATTACH_IF_VALID` onto the keeper leg when the booking's scheduled day remains in range), requires explicit `DayTripDecision` (`REASSIGN_LEG` | `PROMOTE_TO_LEG` | `MOVE_PLACES_TO_WISHLIST` | `REMOVE`) on removed base legs, and rejects unsupported `TripLeg -> DayTrip` demotion (`TRIP_LEG_TO_DAY_TRIP_UNSUPPORTED`).
   - **Transit-First Timeline Allocation, Non-Truncating Duration & Strict Transit Reuse**:
     - Non-leg-structure edits (`AddDayTrip`, `ScheduleDayTrip`, `RemoveDayTrip`, `ApplyScheduleProposal`, `FullDaySwap`) never rebuild transits or rewrite `InterLegTransit.departure_day`.
     - Leg-structure mutations (`InsertTripLeg`, `RemoveTripLeg`, `MoveTripLeg`, `PromoteDayTripToTripLeg`) resolve the final `N - 1` transit graph — including validated 1-to-1 endpoint-compatible transit `REUSE` and its `overnight_kind`/`overnight_nights` metadata — **before** allocating leg dates, so reused overnight transits preserve their exact `to_leg.start_day - from_leg.end_day >= overnight_nights` gap.
     - Timeline allocation never silently clamps or truncates stays: any edit where `sum(leg.nights) + sum(tr.overnight_nights) > total_days - 1` (or `leg.end_day > total_days`) fails closed with `INSUFFICIENT_TRIP_DURATION` in both preview and apply unless the Owner extends `total_days` or supplies explicit `REDISTRIBUTE_FUTURE_DAYS` (`redistributed_leg_nights`) reductions on unstarted future legs.
     - Valid unchanged `InterLegTransit.departure_day` values (including early custom departures before `from_leg.end_day`) are preserved verbatim; any preserved transit whose departure day must shift is surfaced in preview alongside shifted downstream legs, shifted boundary transits, shifted Day-Trips, and standalone `HARD_BOOKING` schedule items (`affected_hard_booking_item_ids`).
     - `REUSE` requires origin/destination city and connected segment endpoints to match an unclaimed newly created pair (failing closed with `INCOMPATIBLE_TRANSIT_REUSE` or `DUPLICATE_TRANSIT_REUSE_TARGET`), and broken transits are derived strictly from the full resulting leg-pair difference (covering transits displaced by same-city merges as well as direct removals).
   - **Day-Trip Promotion (`PromoteDayTripToTripLeg`)**: Mid-stay promotion splits the base leg (`Tokyo -> Nikko -> Tokyo`) using a single shared leg builder across preview and apply, **moves** Day-Trip activities and valid Day-Trip bookings to the promoted leg with zero duplication, re-anchors later sibling Day-Trips to the return leg, checks `<= 30` legs, `<= 90` days, and non-truncated duration **after** splitting (projecting both overnight-reuse and non-reuse timelines), and surfaces affected base-leg, downstream, or outgoing transit `HardBooking`s for explicit Owner disposition.
   - **Absolute `HardBooking` Protection**: No structural edit, `ApplyScheduleProposal`, or `FullDaySwap` may silently shift, modify, mark `NEEDS_REVIEW`, or delete a `HardBooking` record or standalone `HARD_BOOKING` schedule item. Impact preview computes affected bookings and items from the **complete proposed timeline** (including downstream shifted legs/transits/boundaries when removing or moving an earlier leg). Affected `HardBooking`s require explicit `REATTACH_IF_VALID` (valid only when the target exists, its recalculated stay window / transit departure day / boundary movement window still covers `scheduled_day`, and no linked scheduled `HARD_BOOKING` item falls out of window) / `KEEP_IN_NEEDS_REVIEW` / `CANCEL_OPERATION`; `FullDaySwap` moves `FLEXIBLE` and (when confirmed) `PINNED` items while leaving every `HARD_BOOKING` locked on its original day; overlapping proposals require explicit confirmation and mark colliding flexible items `NEEDS_REVIEW` while leaving the `HardBooking` untouched.
   - **Fail-Closed Post-Condition Invariant Check**: `assert_plan_invariants()` runs before every `ApplyStructureChange` return, verifying `N - 1` continuity, pairwise leg adjacency, non-truncated stay spans (`leg.end_day - leg.start_day >= leg.nights`), whole-trip night capacity (`sum(leg.nights) + sum(tr.overnight_nights) <= total_days - 1`), overnight transit gaps (`to_leg.start_day - from_leg.end_day >= tr.overnight_nights` and `tr.departure_day + tr.overnight_nights <= to_leg.start_day`), strict chronological leg/transit/Day-Trip monotonicity, zero adjacent same-city legs, valid Day-Trip bases, exact boundary transit parity and movement windows (`START` in `1..first_leg.start_day` supporting `AC-ST02` pre-stay outbound travel; `END` in `last_leg.end_day..total_days` supporting post-stay overnight returns), zero duplicate schedule items, zero dangling or out-of-window/mismatched `ACTIVE` bookings, and zero out-of-window `SCHEDULED` `HARD_BOOKING` items.

## 3. Decision — `TIME-01`: Temporal Types, DST Probing, Date-Line, Device Zone & Materialization

### 3.1. Six Distinct Temporal Types (No Single-Timestamp Compromise)

| Time Basis | Stored Representation | UTC Instant Semantics | Primary Use Cases |
| --- | --- | --- | --- |
| **`FIXED_INSTANT`** | `utc_instant` (UTC) + `iana_timezone` + `original_local_date/time` + `offset_at_confirmation_seconds` + `tzdb_version` | Authoritative UTC instant; local display renders in `iana_timezone` | Flights, trains, confirmed `HardBooking` transits, Trip start/end activation boundaries |
| **`FIXED_LOCAL`** | `local_date` + `local_time` + `iana_timezone` + `disambiguation` + `fold` (`0`\|`1`) + `offset_at_confirmation_seconds` + `tzdb_version` | **Derived** `derived_utc_instant`; wall clock is authoritative across `tzdb` updates | Dinners, museum visits, hotel check-in/out, destination-local reminders |
| **`RELATIVE_DAY`** | `day_index` (`>= 1`) + optional naive `local_time` + `leg_id` + `iana_timezone` + `target_basis` | **`None` (strictly no fabricated UTC instant)** prior to materialization | `Exploring` / pre-dated `Planning` schedules (`Day 1..N`) |
| **`DATE_ONLY`** | Pure ISO calendar `date` | None (immune to timezone conversion) | Passport/visa expiry dates, undated daily passes |
| **`RECURRING_LOCAL`** | `start_date`, `end_date`, `local_time`, `iana_timezone`, explicit DST policies | Expanded per occurrence across DST boundaries | Daily medication / check-in local reminders |
| **`UTC_INSTANT`** | Strict UTC-aware `datetime` | Authoritative UTC | Audit events, sync cursors, system logs |

- **Strict IANA identifiers only**: Raw offset strings (`"UTC+7"`, `"EST"`) are rejected; all stored zones must be canonical IANA keys (`"Asia/Ho_Chi_Minh"`, `"America/New_York"`, `"Pacific/Chatham"`, `"UTC"`).
- **Runtime `tzdb_version` pinning**: Backend Python 3.14 uses stdlib `zoneinfo` backed by explicit IANA `tzdata` (`tzdata.IANA_VERSION`, currently `iana-2026f`) so every materialized event records the exact `tzdb_version` active at confirmation.

### 3.2. Exact DST Gap & Fold Classification (Never Silently Guess)

- Every `(local_date, local_time, iana_timezone)` resolution probes `fold=0` and `fold=1` round-trips against UTC (and on mobile TypeScript, samples surrounding offsets via `Intl.DateTimeFormat` + round-trip verification):
  - **`UNAMBIGUOUS`**: Both folds round-trip to the exact same unique UTC instant.
  - **`AMBIGUOUS_LOCAL_TIME`** (fall-back repeated hour): Both folds round-trip to two distinct UTC instants (`earlier` `fold=0` < `later` `fold=1`). Default policy is **`REJECT`** (returns both candidates + offsets for user confirmation); explicit choices select `EARLIER` (`fold=0`) or `LATER` (`fold=1`).
  - **`NONEXISTENT_LOCAL_TIME`** (spring-forward skipped gap): Neither fold round-trips back to the requested wall clock. Binary search computes the exact first valid post-gap UTC instant (`NEXT_VALID`, e.g., `02:30 -> 03:00`) and gap-shifted instant (`SHIFT_FORWARD`, e.g., `02:30 -> 03:30`) across 1-hour, 30-minute (`Australia/Lord_Howe`), 45-minute (`Pacific/Chatham`), and 24-hour (`Pacific/Apia`) jumps. Default policy is **`REJECT`** so UI preview prompts the user rather than silently shifting times.

### 3.3. Date-Line Crossings, Midnight Spans, Device-Zone Invariance & `tzdb_version` Audits

1. **International Date Line & Midnight Spans**:
   - Multi-zone transits (`TransitTemporalSpan`) validate `arrival.utc_instant > departure.utc_instant` (never rejecting eastbound crossings where `arrival.local_date < departure.local_date`), sort chronologically strictly by UTC instant, emit signed local calendar day-delta badges (`(-1 day)` for `Pacific/Auckland -> Pacific/Pago_Pago`; `(+1 day)` for `Pacific/Honolulu -> Asia/Tokyo`), and surface timezone transition dividers.
   - Local activities spanning `00:00` compute `end_utc = start_utc + duration_minutes` and project cleanly onto the next local calendar date (`+1 day`).
2. **Device Timezone Invariance**:
   - Event local displays, chronological timeline sort order, reminder UTC fire instants, and `Trip` effective boundary activation (`PLANNING -> ACTIVE -> COMPLETED`, e.g., Bangkok `20:00 +07:00`) depend strictly on event/boundary `iana_timezone` and UTC instants — verified 100% invariant across device zones from `Pacific/Pago_Pago` (`UTC-11`) to `Pacific/Kiritimati` (`UTC+14`).
3. **Two-Phase Date Materialization & Non-Destructive `tzdb_version` Upgrade Audit**:
   - `preview_materialize_trip_dates` inspects all `RELATIVE_DAY` items non-destructively, validating `1 <= day_index <= total_days` (`out_of_range_item_ids` sets `can_apply_directly = False` and blocks apply with `RELATIVE_DAY_OUT_OF_TRIP_RANGE`), surfacing `UNRESOLVED_DST_TIME` diagnostics and out-of-range `HardBooking` conflicts, and binding **every** applied semantic field (`title`, `day_index`, `leg_id`, `target_basis`, `duration_minutes`, `is_hard_booking`, `resolutions`, `existing_hard_bookings`, `tzdb_version`) into the RFC 8785 JCS `preview_hash` before `apply_materialize_trip_dates` commits materialized events with `tzdb_version`.
   - `audit_tzdb_upgrade` re-evaluates stored events against a newer `TzProvider` **without mutating source records**: flags `FIXED_LOCAL_UTC_SHIFT` (reminder reschedule required), `FIXED_LOCAL_BECAME_AMBIGUOUS` / `FIXED_LOCAL_BECAME_NONEXISTENT` (user review required, while suppressing false positives when an already-disambiguated fold/offset/UTC still matches!), and `FIXED_INSTANT_LOCAL_DISPLAY_SHIFT` (UTC instant preserved, local display drift flagged for review).

## 4. `MONEY-01`: Monetary Precision, FX Snapshots & Budget Views — **[PENDING `MONEY-01`]**

> [!WARNING]
> **Not yet executed or verified.** This section is reserved for the upcoming **`MONEY-01`** Sprint 0 spike (minor-unit integer storage, string decimal serialization, 0/2/3-decimal currencies, deterministic rounding, immutable FX snapshots, and three-view baseline/forecast/actual budget anti-double-counting including `EC-01.1` set-once `UNSET -> SET` baseline). **Do not accept or finalize `ADR-005` until `MONEY-01` passes and completes this section.**

## 5. Consequences, Evidence & Rollback Path (Draft for `ROUTE-01` & `TIME-01`)

### Verified Local Evidence (`2026-12-02`)

Full reproducible outputs are documented in [ROUTE-01 & TIME-01 Evidence Report](../spikes/route-01-time-01-evidence.md):

- **Python pure-domain verification**: `28` new `ROUTE-01` & `TIME-01` tests (`19` `ROUTE-01` + `9` `TIME-01`; `210` total backend fast tests passed in `9.91s`), including `500` seeded randomized multi-step route command sequences (`>= 2,500` commands, `>= 1,000` accepted transitions) enforcing non-truncated stay spans, overnight transit gaps, pre-stay/post-stay boundary movement windows (`AC-ST02`), shifted-timeline booking protection, and strict chronological leg/transit/Day-Trip monotonicity, `1,000` randomized IANA round-trips across `19` curated zones, and `14,400` exhaustive minute-by-minute DST transition probes across `5` Northern/Southern/half-hour/quarter-hour zones, plus AST verification of zero framework imports.
- **Cross-language Python <-> TypeScript conformance**: `4` mobile Jest conformance tests (`42` total mobile Jest tests across `6` suites passed in `10.47s`, `tsc --noEmit` exit `0`) executing the shared `conformance_vectors_v1.json` fixture (including negative transit option-selection and option-overnight vectors) with byte-identical RFC 8785 JCS SHA-256 digests, route validation, DST gap/fold probing, and date-line spans.
- **Zero production pollution**: `contracts/openapi.json`, `backend/uv.lock`, `apps/mobile/pnpm-lock.yaml`, and the production Android Metro/Hermes JS bundle (`1196` modules, `3,575,369` bytes, unchanged hash `a9fa0893586a31aa69cb685d09b2fbec`) remain completely untouched.

### Trade-offs, Production Obligations & Rollback Path

- **Dual-language rule maintenance**: Implementing preview logic in both Python and TypeScript avoids shipping a cross-language runtime bridge but requires maintaining shared versioned conformance fixtures (`conformance_vectors_v*.json`) in CI for every rule-set bump (`RULE_SET_VERSION`). Any preview mismatch safely fails closed on sync via `409 REPREVIEW_REQUIRED` (`ADR-004`).
- **Tzdb deployment hygiene**: Production containers and CI images must keep `tzdata` updated on a tracked cadence and run `audit_tzdb_upgrade` via a background job (`JOB-01`) whenever `tzdb_version` advances so destination-local reminders stay accurate without silent source mutation.
- **Prototype disposition**: `backend/tests/unit/spike_route_time_01/` and `apps/mobile/tests/spike_route_time_01/` stay strictly test-isolated until `GATE-A-PASSED` and `R1.1 Explore & Plan`, when the verified domain kernels will be promoted into production `backend/src/travel_partner/modules/route/` and `apps/mobile/src/domain/` alongside real persistence and OpenAPI contracts.
- **Rollback path**: Because `ROUTE-01` and `TIME-01` are currently isolated pure-domain prototypes with zero production schema or API coupling, reversing or splitting `ADR-005` (e.g., into separate Route/Time and Money ADRs if `MONEY-01` reveals distinct trade-offs) carries zero migration or runtime rollback risk.
