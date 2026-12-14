# `R1.2-B1` Execution Domain Contract (`execution-rules/v1`)

| Attribute | Value |
| --- | --- |
| Rule Set Version | `execution-rules/v1` |
| Conformance Fixture | `contracts/conformance/execution-v1.json` (`execution-conformance/v1`) |
| Boundary Type | Internal pure domain contract (Python authority + Hermes-safe TypeScript mirror). **Not** an HTTP, OpenAPI, Sync wire, or database schema contract. |
| Python Ownership | `backend/src/travel_partner/modules/itinerary/domain/{execution_types,execution_conflicts,execution_transforms}.py` + `temporal.py` |
| TypeScript Ownership | `apps/mobile/src/domain/schedule/{types,conflicts,transforms,index}.ts` + `apps/mobile/src/domain/time/index.ts` |
| Reused Baselines | `ADR-005` (`ROUTE-01`, `TIME-01`, `MONEY-01`), `canonicalize_jcs` / `compute_jcs_sha256` (RFC 8785), `haversine_distance_meters` |

---

## 1. Purity, Determinism & Limits

1. **Zero I/O or ambient state**: Every function accepts explicit `now_utc` / `resume_after_utc` / `cutoff_utc`, `tzdb_version`, `device_timezone`, availability/overrides, travel estimates, coordinates, bookings, and monetary quotes as immutable arguments. No clock reads, network calls, database/storage access, UI/framework imports, random IDs, or in-place mutation of inputs.
2. **Device timezone invariance**: `device_timezone` is validated as a canonical IANA identifier and never influences effective trip state, chronological UTC ordering, conflict outputs, or `preview_input_hash`.
3. **Explicit unknowns (fail-closed, never fabricate)**:
   - Missing opening hours (`status = "UNKNOWN"` or absent `PlaceAvailability`) emit `MISSING_OPENING_HOURS` diagnostic; availability is never fabricated.
   - Missing travel duration (`duration_minutes = None` or absent `TravelEstimate`) emits `MISSING_TRAVEL_ESTIMATE` or `UNKNOWN_TRAVEL_DURATION`; `0` minutes is never fabricated (direct time overlaps are still caught as Red errors).
   - Missing cost (`cost_minor = None`) yields `None` cost delta + `UNKNOWN_TRANSPORT_COST`; `0` cost is never fabricated.
   - Missing coordinates (`location = None`) yields `distance_meters = None` or `backup_anchor_source = "UNAVAILABLE"` + `BACKUP_ANCHOR_UNAVAILABLE`; coordinates are never fabricated.
   - `RELATIVE_DAY` items never receive fabricated UTC instants.
4. **Hard ASR-14 bound**: Schedule item count `0 <= len(items) <= 1000` is valid. Any input with `len(items) > 1000` fails closed with `SCHEDULE_ITEM_LIMIT_EXCEEDED` without silent truncation.
5. **Exact numeric representation**: Monetary amounts use strict integers (`int` in Python, `bigint` or canonical integer strings in TS) and `Money`/`FxRateSnapshot` (`iso4217-subset/v1`). Coordinates in canonical JCS hashes serialize as canonical trimmed decimal strings (zero IEEE-754 floats inside RFC 8785 JCS payloads).

---

## 2. Core Immutable Inputs & Enumerations

| Concept | Allowed Canonical Values | Notes |
| --- | --- | --- |
| `ScheduleItemKind` | `SINGLE_PLACE`, `FREE_REST`, `COMPOSITE_TOUR` | `FREE_REST` is valid with `place_id = null`; `COMPOSITE_TOUR` links `child_place_ids` and optional `meals_included`. |
| `ScheduleFixity` | `FLEXIBLE`, `PINNED`, `HARD_BOOKING` | Only `FLEXIBLE` (non-`FIXED_INSTANT`, `PLANNED`, in-scope) items may be shifted/mutated by Ripple or Disruption. |
| `ExecutionStatus` | `PLANNED`, `DONE`, `SKIPPED` | `DONE` items are historical and immutable; `SKIPPED` items are inactive on the timeline. |
| `ScheduleStatus` | `SCHEDULED`, `UNSCHEDULED`, `NEEDS_REVIEW` | Only `SCHEDULED` (and `NEEDS_REVIEW` if retaining a scheduled time slot in conflicts) participate in active timeline conflicts. |
| `ExecutionTimeBasis` | `FIXED_INSTANT`, `FIXED_LOCAL`, `RELATIVE_DAY` | `FIXED_INSTANT` is immutable across shifts/disruptions; `FIXED_LOCAL` probes DST via `TIME-01`; `RELATIVE_DAY` has `start_utc = null`. |
| `TransportMode` | `WALK`, `PUBLIC_TRANSIT`, `TAXI`, `MOTORBIKE_SELF_DRIVE`, `CAR_SELF_DRIVE`, `BIKE`, `PLANE`, `TRAIN`, `BUS`, `FERRY`, `PRIVATE_TRANSFER`, `CUSTOM` | `MOTORBIKE_SELF_DRIVE` and `CAR_SELF_DRIVE` trigger `EC-04.6` advisory when switching off mid-day. |
| `PlaceAvailabilityStatus` | `KNOWN_OPEN`, `KNOWN_CLOSED_HOLIDAY`, `KNOWN_CLOSED_REGULAR`, `UNKNOWN` | Trip-only `PlaceOpeningOverride` (requiring non-empty `reason`) takes strict precedence without mutating shared `PlaceAvailability`. |
| `DisruptionTrigger` | `DELAY`, `CANCELLATION`, `PLACE_CLOSED`, `BAD_WEATHER` | User-triggered manual preview of the remaining day only. |
| `BackupAnchorSource` | `CURRENT_LOCATION`, `LAST_COMPLETED_ITEM`, `NEXT_SCHEDULED_ITEM`, `UNAVAILABLE` | Deterministic fallback order (`EC-06.3`, `EC-06.5`). |

### Warning Thresholds (`TripWarningSettings`, `BR-04.10`)
- `long_travel_minutes`: integer in `[15, 300]`, default `60`. Triggered strictly when `duration_minutes > long_travel_minutes`.
- `continuous_density_hours`: integer in `[2, 12]`, default `5` (`300` minutes). Triggered strictly when continuous active span `> continuous_density_hours * 60`.
- Per-category toggles: `peak_overlap_enabled`, `long_travel_enabled`, `backtracking_enabled`, `continuous_density_enabled`, `missing_meal_enabled` (all default `true`). Toggles never suppress Red errors.

### Source Revisions (`SourceRevisions`)
- `trip_version >= 1`, `plan_revision >= 1`, `settings_revision >= 1`
- `item_revisions`: map of `item_id -> int >= 1` (canonically sorted by `item_id`)
- `booking_revisions`: map of `booking_id -> int >= 1` (canonically sorted by `booking_id`)
- `availability_revision`: non-empty trimmed string
- `travel_estimates_revision`: non-empty trimmed string

---

## 3. Conflict Engine (`evaluate_schedule_conflicts` / `evaluateScheduleConflictsTs`)

Active dated items (`schedule_status in ("SCHEDULED", "NEEDS_REVIEW")` and `execution_status != "SKIPPED"`) are ordered strictly by `(start_utc_ms, end_utc_ms, item_id)` — never lexicographic wall time.

### 3.1. Red Findings (`severity = "RED"`, `dismissible = false`, never suppressible)
| Code | Trigger Semantics |
| --- | --- |
| `PLACE_CLOSED` | Effective availability (trip override first, else `PlaceAvailability`) is closed (`KNOWN_CLOSED_HOLIDAY`, `KNOWN_CLOSED_REGULAR`, override `is_closed = true`), OR any constant-offset UTC sub-interval of the real visit `[start_utc, end_utc)` steps outside every single open window (`window.start_minute * 60 <= seg_start_sec && seg_end_sec <= window.end_minute * 60`, splitting at every exact DST transition including fall-back folds, spring-forward gaps, cross-midnight windows, and prior-day overnight tails). Endpoint equality is valid (open). |
| `SCHEDULE_OVERLAP_OR_TRAVEL_GAP` | Direct time overlap between non-`HARD_BOOKING` target items (`prev.end_utc > curr.start_utc`), or consecutive items with known `travel_minutes` where `prev.end_utc + travel_minutes > curr.start_utc` (strict; equality is valid). |
| `HARD_BOOKING_ENCROACHMENT` | Any earlier active item reaches a `HARD_BOOKING` item strictly after its required check-in deadline `hb.start_utc - effective_check_in_buffer_minutes` (via direct overlap or `prev.end_utc + travel_minutes > deadline`), or overlaps `[hb.start_utc - buffer, hb.end_utc]`. Exact endpoint equality is valid. `details.encroachment_minutes` is exact positive integer minutes. |
| `DAY_BOUNDARY_OVERFLOW` | A Ripple Shift or Disruption delay moves a `FIXED_LOCAL` or `RELATIVE_DAY` item's start or end across the destination local calendar day boundary when it did not previously span midnight. When a `RELATIVE_DAY` shifted start itself falls outside `[00:00:00, 23:59:59]`, the shift is never silently clamped; the preview fails closed with `UNREPRESENTABLE_RELATIVE_DAY_START` (even under `KEEP_NEEDS_REVIEW`) until an explicit structural resolution (`SKIP_TO_BACKUP` / `DEFER_TO_DAY`) is supplied. |

### 3.2. Yellow Findings (`severity = "YELLOW"`, `dismissible = true`)
| Code | Trigger Semantics |
| --- | --- |
| `PEAK_HOURS_OVERLAP` | Enabled & visit interval strictly overlaps any `peak_windows` entry (`overlap_minutes > 0`; endpoint touch is not overlap). |
| `LONG_TRAVEL_SEGMENT` | Enabled & consecutive segment has known `duration_minutes > warning_settings.long_travel_minutes`. |
| `ROUTE_BACKTRACKING` | Enabled & consecutive same-leg/same-day triple `(A, B, C)` has explicit `travel_estimate.backtracking_detected = true` OR (`backtracking_detected is null`, all 3 coordinates known, `dist(A,B) >= 500m`, `dist(B,C) >= 500m`, `dist(A,B) + dist(B,C) > 1.5 * max(dist(A,C), 1)`, and `dist(A,C) < dist(A,B)`). |
| `CONTINUOUS_DENSE_SCHEDULE` | Enabled & unbroken active streak (reset by `FREE_REST`, meal item, or unscheduled free rest gap `>= 30m` after travel) exceeds `continuous_density_hours * 60` minutes. |
| `MISSING_MEAL_WINDOW` | Enabled & destination-local non-`FREE_REST` scheduled items span across `LUNCH` (`11:00–14:00`, `[660, 840]`) or `DINNER` (`18:00–21:00`, `[1080, 1260]`) without any overlapping meal (`is_meal` / `is_meal_venue`), `COMPOSITE_TOUR` with `meals_included = true`, or `FREE_REST` covering `>= 30m` of the window. |
| `SELF_DRIVE_VEHICLE_LEFT_BEHIND` | Earlier segment on the same day uses `MOTORBIKE_SELF_DRIVE` or `CAR_SELF_DRIVE` and a subsequent segment switches to a non-self-drive mode (`EC-04.6`). |

### 3.3. Finding Identity, Dismissal & Ordering
- Every finding carries deterministic:
  - `finding_fingerprint`: `sha256(jcs({"code", "affected_item_ids", "scope_key"}))`
  - `input_revision_hash`: `sha256(jcs(material_trigger_inputs))`
- A `WarningDismissal` suppresses a Yellow finding **only** when `severity == "YELLOW"` AND both `finding_fingerprint` and `input_revision_hash` match. Attempting to dismiss a Red finding emits diagnostic `RED_ERROR_NOT_DISMISSIBLE` and leaves the Red finding active.
- Outputs are deterministically sorted:
  - `red_errors`, `yellow_warnings`, `dismissed_warnings` by `(code, affected_item_ids, finding_fingerprint)`
  - `diagnostics` by `(code, affected_item_ids, detail_key)`

---

## 4. Effective Trip State (`compute_effective_trip_state` / `computeEffectiveTripStateTs`)

Evaluates strictly against supplied UTC boundary instants (`start_boundary_utc`, `end_boundary_utc`) and supplied `now_utc` (no ambient clock, no anchor persistence):
1. Validate `stored_state in {"PLANNING", "ACTIVE", "COMPLETED"}`, valid UTC ISO strings, `end_boundary_utc >= start_boundary_utc`, and valid IANA `device_timezone` (unused in comparison).
2. If `stored_state == "COMPLETED"` or `now_utc >= end_boundary_utc` -> `"COMPLETED"`.
3. Else if `stored_state == "ACTIVE"` or `now_utc >= start_boundary_utc` -> `"ACTIVE"`.
4. Else -> `"PLANNING"`.

---

## 5. Two-Phase Preview -> Apply Semantics (`execution-rules/v1`)

All three operations (`ripple_shift`, `disruption_recovery`, `transport_switch`):
1. **Hash completeness**: `preview_input_hash = sha256(jcs(canonical_envelope))` binds `operation`, `rule_set_version`, `trip_id`, `plan_id`, `trip_currency`, `tzdb_version`, `source_revisions`, all normalized legs/items/bookings/settings/availabilities/overrides/travel_estimates/dismissals/backups, and the complete request + DST resolutions + decisions (excluding `device_timezone`).
2. **Apply verification**: Re-validates `rule_set_version`, `operation`/`trip_id`/`plan_id`, `source_revisions` (`STALE_PREVIEW_REVISION`), recomputed `preview_input_hash` (`PREVIEW_HASH_MISMATCH`), and `fresh.can_apply` (`DECISION_REQUIRED` / `UNRESOLVED_DST_TIME` / `HARD_BOOKING_DETACH_CONFIRMATION_REQUIRED`). Failed apply performs zero mutation.
3. **Proposed Domain Effects (no I/O)**: Apply returns `(updated_context, preview, proposed_effects)` where `proposed_effects` contains explicit typed records (`BACKUP_RETURN`, `NEEDS_REVIEW_FLAG`, `DEFER_TO_DAY`, `BACKUP_SWAP`, `BOOKING_DETACH_INTENT` with `external_vendor_cancelled = false`, `SEGMENT_TRANSPORT_UPDATE`, `BUDGET_COST_IMPACT`) sorted deterministically by `(effect_type, target_id, reason_code)`.

---

## 6. Canonical Error Codes

`INVALID_ENUM`, `INVALID_IDENTIFIER`, `INVALID_REVISION`, `INVALID_TIME_VALUE`, `INVALID_DURATION`, `INVALID_COORDINATES`, `INVALID_WARNING_THRESHOLD`, `INVALID_MONEY_VALUE`, `DUPLICATE_ID`, `CROSS_SCOPE_REFERENCE`, `SCHEDULE_ITEM_LIMIT_EXCEEDED`, `UNRESOLVED_DST_TIME`, `RELATIVE_DAY_UNMATERIALIZED`, `MIXED_TIME_BASIS_UNCOMPARABLE`, `INVALID_RULE_SET_VERSION`, `STALE_PREVIEW_REVISION`, `PREVIEW_HASH_MISMATCH`, `PREVIEW_SCOPE_MISMATCH`, `DECISION_REQUIRED`, `INVALID_DECISION`, `PROTECTED_ITEM_MUTATION_FORBIDDEN`, `HARD_BOOKING_DETACH_CONFIRMATION_REQUIRED`, `INVALID_RIPPLE_DELTA`, `INVALID_DISRUPTION_TRIGGER`, `INVALID_TRANSPORT_SWITCH`, `CURRENCY_MISMATCH`.
