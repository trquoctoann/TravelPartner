# `R1.2 Execute Solo` — Technical Implementation Plan

| Attribute | Value |
| --- | --- |
| Milestone / Target | **`R1.2 Execute Solo`** (daily itinerary execution, `ScheduleItem` & `HardBooking` management, Solo Checklist, Today View, Ripple Shift, manual disruption recovery, live transport switching, and background trip-lifecycle transitions on top of `R1.1`) |
| Document Status | **Batch Plan (`v1.2`, 2026-12-09) — R1.1 predecessor accepted locally at `93fdc28`; ADR-007 v1.0 Candidate 1 production design accepted. B0 assignment/checklist prepared; B0 implementation and independent acceptance remain pending. B1–B6 are not assigned by this planning handover.** |
| Predecessor Milestone | **R1.1 Explore & Plan accepted locally at `93fdc28afecf083021dcda9d99f6b444631fefd6`**, retaining platform deferrals; [acceptance/evidence provenance §6.7](r1-1-explore-and-plan-evidence.md#67-final-local-acceptance-record-2026-12-09). No reopened device or Foundation gate. |
| Completed Pre-Slice Discovery | **JOB-01 accepted locally at `28be72d` (8/8 experiments)** — [historical plan](spikes/job-01-plan.md), [evidence](spikes/job-01-evidence.md), [ADR-007 v1.0 (Accepted for Candidate 1 production design)](adr/007-transactional-outbox-and-background-jobs.md). Do not restart discovery. |
| Accepted Architectural Baselines | [ADR-002](adr/002-mobile-native-architecture-and-local-storage.md), [ADR-003](adr/003-postgres-rls-and-data-access.md), [ADR-004](adr/004-sync-protocol-and-offline-engine.md), [ADR-005](adr/005-route-time-and-money-invariants.md), [ADR-006](adr/006-offline-security-and-private-vault-storage.md), [ADR-008 (`v1.2`, List-First)](adr/008-map-geocoding-routing-and-fallback.md), [Reliability Contracts](reliability-contracts.md), [Sync `v2` Contract](sync-v2-contract.md) |
| Owners | Technical Architect / Tech Lead + Backend + Mobile + QA |

> [!IMPORTANT]
> **Current Entry Decisions and Assignment Boundary**:
> 1. **R1.1 predecessor gate satisfied:** Prior reviewer accepted R1.1 locally at `93fdc28`; physical B7-B/retest and retirement complete, deferrals preserved ([evidence §6.7](r1-1-explore-and-plan-evidence.md#67-final-local-acceptance-record-2026-12-09)).
> 2. **ADR-007 production-design promotion settled:** v1.0 selects Candidate 1 based on JOB-01 acceptance at `28be72d`. Migration 0008 and all B0 production deliverables/checks remain pending; architecture acceptance is not implementation acceptance.
> 3. **Bounded next assignment prepared:** [Gemini B0 prompt](r1-2-b0-implementation-prompt.md) and [acceptance checklist](r1-2-b0-acceptance-checklist.md) govern the next explicitly assigned implementation. This planning handover changes documentation only and performs no application code changes, commits or pushes. B1–B6 and redesign implementation are outside it.
> 4. **Aligned directions (§10) retained:** Normalized execution authority/derived v2 projections, Candidate 1 worker boundary, future Sync v3 retaining v1/v2, and durable reminder hooks with R1.3 delivery/UI.

---

## 1. Scope, Explicit Exclusions, Dependencies & Requirement Traceability

### 1.1. In-Scope for `R1.2 Execute Solo` (Solo Owner MVP)

`R1.2` operationalizes a finalized `TripPlan` (`PLANNING` / `ACTIVE`) into a resilient, offline-first daily travel execution companion without compromising any `R1.1` route, temporal, budget, or security invariant:

```mermaid
flowchart LR
  S["1. Schedule & Lodging\nSingle / Free / Composite Tour\n3-Tier Transport Settings\nRed Error & Yellow Warning Engine"] --> H["2. HardBooking & Needs Review\nFIXED_INSTANT vs FIXED_LOCAL\nBudget Forecast Replacement\nNon-Destructive Resolution"]
  S --> C["3. Solo Checklist & Today View\nManual Checklist Lifecycle\nUTC-Ordered Today Timeline\nAuto Leg & TZ Context Switch"]
  H --> R["4. Ripple Shift & Disruption\nFlexible-Only Shift Preview\nDelay / Cancel / Closed / Weather\nLive Transport Switch Preview"]
  C --> R
  L["5. Trip Lifecycle & JOB-01\nAuto PLANNING->ACTIVE->COMPLETED\nManual 24h Activate / Cancel / Archive\nOffline Effective State + Skew Guard"] --> C
```

1. **`ScheduleItem` & Lodging Management**:
   - Three activity kinds (`BR-04.1`): **Single Place** (linked to a `Place`), **Non-Place Free/Rest Block** (valid unanchored rest gap), and **Composite Tour Block** (fixed pickup `HardBooking`, links multiple child places marked scheduled for that leg, optional `meals_included`).
   - Fixity levels (`BR-04.3`): `FLEXIBLE`, `PINNED` (user-fixed time/day; preserved by Ripple Shift; toggleable), and `HARD_BOOKING` (strictly protected).
   - Multi-lodging per `TripLeg` (`BR-04.11`: check-in/out local date & time, address, occupants, estimated cost, optional Booking link; 0-night legs and overnight-on-transport transits exempt from missing-lodging warnings per `BR-04.2`).
   - 3-tier transport settings (`BR-04.7`, `EC-04.6`): standard urban + inter-leg + custom local modes, per-leg default mode / max walk threshold (`5–60m` or off) / `prefer_door_to_door` (`limited_walking / heavy_luggage`), per-segment mode & manual duration/cost overrides, and soft self-drive return-pickup reminder.
   - Real-time conflict detection (`BR-04.9`, `BR-04.10`, `EC-04.4`, `AC-04.2`, `AC-04.23`): non-dismissible **Red Errors** (*Place Closed* respecting trip-local overrides, *Overlap / Insufficient Travel Time*, *HardBooking Encroachment*) and configurable, individually dismissible **Yellow Warnings** (*Peak Hours Overlap*, *Long Travel `15–300m` / Backtracking*, *Continuous Dense Schedule `2–12h` / Missing Meal `11:00–14:00` or `18:00–21:00`*).
   - Wishlist linkage (`BR-03.2`, `BR-03.9`, `EC-03.3`, `EC-04.1`): removing a scheduled place returns it to `Backup` (never silent deletion); shortening a leg returns affected `FLEXIBLE`/`PINNED` items to `Unscheduled`.
   - Hard server-enforced limit: `<= 1,000` schedule items per trip (`ASR-14`).
2. **`HardBooking` Management & Non-Negotiable Protection**:
   - First-class `Booking` creation/editing/cancellation anchored to `LEG`, `TRANSIT`, `BOUNDARY_TRANSIT`, or `DAY_TRIP` targets, producing one or more `HARD_BOOKING` schedule items (`FIXED_INSTANT` for flights/trains/transits; `FIXED_LOCAL` for hotels/dinners/timed entries).
   - Checklist completion **never** auto-promotes an activity to `HardBooking` (`BR-06.2`, `AC-06.3`); explicit confirmed time, place, and user confirmation are mandatory.
   - Budget integration (`BR-07.13`, `AC-07.7`): confirmed bookings persist `BudgetBookingCommitment` records replacing their linked `BudgetEstimateItem` once in `CurrentForecast` (failing closed on `included_in_main_ticket = true` conflicts; falling back cleanly on cancellation).
   - Non-destructive `NeedsReviewEntry` resolution (`NFR-12`: reattach to valid target/day, edit booking details, or mark cancelled/resolved while preserving audit history). TravelPartner never cancels external vendor reservations (`BR-04.9`, `EC-04.8`).
3. **Solo Checklist & Today View (Live Trip Mode)**:
   - Manual Solo Checklist (`NOT_STARTED -> IN_PROGRESS -> DONE | SKIPPED`, phase/category, optional `DATE_ONLY` due date, notes, optional `place_id`/`booking_id` link); adding a `requires_advance_booking` place suggests a checklist task with lead time (`BR-03.4`); completing/editing cancels/updates future reminder hooks without back-firing past milestones (`BR-08.9`).
   - One-handed **Today View** ordered chronologically by true UTC instant / destination-local time (`BR-04.2`, `BR-04.6`), rendering timezone-change dividers, midnight-crossing spans, Transit & Luggage Gap notes, automatic leg-context switching immediately after an `InterLegTransit` (`BR-06.3`), and quick actions (`Done`/`Skipped`, `Ripple Shift`, `Defer`, nearest `Backup` swap anchored to current location or explicit fallback anchor per `EC-06.3`/`EC-06.5`, and live transport switch).
4. **Ripple Shift (`BR-06.4`, `AC-06.1`)**:
   - Two-phase `Preview -> Apply` shifting strictly `FLEXIBLE` items by a user delta while keeping `PINNED` and `HARD_BOOKING` items immovable.
   - Surfaces Red Errors (HardBooking/buffer encroachment, closing hours, day-boundary overflow) with mandatory user choices: `Cancel`, `Shorten or Skip flexible items` (prompting `Backup` return for skipped items), or `Apply keeping Needs Review warning` (`HardBooking` untouched).
5. **Manual Disruption Recovery & Live Transport Switch (`BR-04.13`, `BR-06.5`, `BR-06.8`, `EC-06.3`–`EC-06.5`)**:
   - Quick disruption triggers (`Delay`, `Cancellation`, `Place Closed`, `Bad Weather`) run non-mutating "Review remainder of day" preview locking all `HardBooking`s, prioritizing feasible `Must-go` items, and offering shorten / skip-to-Backup / defer / nearby-Backup-swap actions.
   - Live Transport Switch requires mandatory Impact Preview showing (a) travel-time delta, (b) cost delta vs planned mode and optional entered real-time price (`AC-06.2`), and (c) schedule impact (one-tap "Switch & Ripple Shift" when only flexible items shift; explicit Red Error or HardBooking detachment confirmation per `EC-06.4` on inter-leg booked transits).
6. **Trip Lifecycle Transitions & Background Auto-Transitions (`BR-ST02`–`BR-ST10`)**:
   - Background worker auto-transitions (`PLANNING -> ACTIVE` at `start_at_utc`, `ACTIVE -> COMPLETED` at `end_at_utc`) via `JOB-01` / `ADR-007` with idempotent outage catch-up, sync-feed emission, and system audit records.
   - Offline mobile `effective_state` computation using synced boundaries + trusted server-time anchor + explicit clock-skew warning (`ADR-005`).
   - Manual lifecycle commands: `trip.activate` (allowed strictly within `24h` before `start_at_utc`; blocked if dates/timezones unset per `AC-ST01`; opening Today View never activates a trip), `trip.complete`, `trip.update_boundaries` (`start_at_utc` immutable while `ACTIVE`; shortening `end_at_utc` blocked if future `HardBooking` falls outside per `AC-ST05`), `trip.cancel`, `trip.archive` / `trip.restore` (preserving exact `previous_status` without re-firing expired reminders per `AC-ST04`), and soft-delete trash guard (`ACTIVE` trips cannot enter trash; 30-day restore window + purge job hook per `BR-ST07`).

### 1.2. Explicit Exclusions (Deferred Beyond `R1.2`)

- **Deferred to `R1.3` (Vault / Money / Reminder)**: Private Vault file uploads, 10 MB / 150 MB quotas, and malware scanning (`DOC-01`, `MOD-05`), `Expense`/`Refund` actual-spending ledger UI (`MOD-07 Lite`; `ActualSpending` stays separated and zero in `R1.2`), and OS local notification scheduling / per-trip reminder management (`MOD-08 Lite`; `R1.2` emits durable cancellation/schedule hooks only).
- **Deferred to `R1.4`**: Full offline hardening soak, `LOAD-01` max-bounds benchmark (`90` days / `30` legs / `1,000` items / `150` MB), and coordinated backup/restore drill.
- **Deferred to `R2` / `R3`**: Multi-member group roles (`Editor`/`Member`/`Ghost`), invites/transfer/removal, Public Share & Visa Export, Trip Clone, Group Voting, Auto Route Optimizer (`BR-04.12`), Subgroup parallel schedules (`BR-04.4`), OCR/Tip extraction, multi-country auto-generated Checklist, automated AI disruption re-planning, Group Cash Pools / Settlement (`MONEY-02`), Price Tracking, community baselines, and interactive native MapLibre (`ADR-008` `v1.2`, Expo SDK `>= 54` upgrade batch).

### 1.3. Exact Requirement Traceability Matrix

| Capability Area | Business Rules & Edge Cases | Mandatory `[R1]` Acceptance Criteria | Key NFRs / ASRs |
| --- | --- | --- | --- |
| **ScheduleItem, Lodging, 3-Tier Transport & Conflict Engine** | `BR-03.2`, `BR-03.3`, `BR-03.9`, `BR-04.1`–`BR-04.3`, `BR-04.6`, `BR-04.7`, `BR-04.9`–`BR-04.11`, `EC-03.3`, `EC-04.1`, `EC-04.3`, `EC-04.4`, `EC-04.6` | `AC-03.2`, `AC-04.2`, `AC-04.6`, `AC-04.23` | `ASR-05`, `ASR-06`, `ASR-14` (`<= 1,000` items), `NFR-03`, `NFR-25`–`NFR-28` |
| **HardBooking Management, Budget Link & Needs Review** | `BR-04.3`, `BR-04.9`, `BR-04.14`, `BR-06.2`, `BR-07.13`, `BR-ST08`, `EC-04.8` | `AC-04.6`, `AC-04.8`, `AC-06.3`, `AC-07.7`, `AC-ST03`, `AC-ST05` | `ASR-05`, `ASR-07`, `NFR-12`, `NFR-21` |
| **Solo Checklist & Today View (Live Trip Mode)** | `BR-03.4`, `BR-04.2`, `BR-04.6`, `BR-06.2`, `BR-06.3`, `BR-06.6`, `BR-06.9`, `BR-08.3`, `BR-08.9`, `EC-06.3`, `EC-06.5` | `AC-06.3`, `AC-06.6`, `AC-08.3`, `AC-NFR-01`–`AC-NFR-03`, `AC-NFR-08` | `NFR-01` (`<= 3s` online / `<= 2s` offline), `NFR-03` (`<= 2s`), `NFR-05`–`NFR-07`, `NFR-25`–`NFR-28` |
| **Ripple Shift** | `BR-04.3`, `BR-06.4` | `AC-06.1` | `ASR-04`, `ASR-05`, `NFR-21` |
| **Manual Disruption Recovery & Live Transport Switch** | `BR-04.13`, `BR-06.5`, `BR-06.8`, `EC-06.3`–`EC-06.5` | `AC-06.2`, `AC-06.5` | `ASR-04`, `ASR-05`, `NFR-23` |
| **Trip Lifecycle & Background Auto-Transitions (`JOB-01`)** | `BR-ST02`–`BR-ST10`, `BR-08.3`, `BR-08.7`, `BR-08.9` | `AC-ST01`–`AC-ST05`, `AC-ST11`, `AC-ST12`, `AC-08.6` | `ASR-06`, `ASR-08`, `ASR-12`, `ASR-13`, `NFR-12` |

---

## 2. Domain Rules & Modular Ownership Boundaries

All backend modules strictly obey `backend/tests/architecture/test_layer_boundaries.py` (`domain/` pure Python with zero FastAPI/SQLAlchemy/SDK imports; `application/` zero FastAPI/SQLAlchemy/SDK imports; `platform/models.py` never imports `modules.*`).

| Module (`backend/src/travel_partner/modules/`) | `R1.2` Ownership & Domain Rules | Integration Hooks Preserved |
| --- | --- | --- |
| **`modules/itinerary/`** | Owns `ScheduleItem`, `TripLodging`, `Booking` (`HardBooking`), `LegTransportSettings`, `NeedsReviewEntry` resolution, real-time Red/Yellow conflict evaluator (`evaluate_schedule_conflicts`), pure two-phase `preview_ripple_shift -> apply_ripple_shift`, `preview_disruption_recovery -> apply_disruption_recovery`, `preview_transport_switch -> apply_transport_switch`, and `TIME-01` temporal/materialization primitives (`compute_effective_trip_state`, `audit_tzdb_upgrade`). | Existing `PreviewStructureChange` / `ApplyStructureChange` continues projecting `BookingRecord` & `ScheduleItemRecord` invariants identically. |
| **`modules/execution/`** *(new module)* | Owns `ChecklistItem` lifecycle (`NOT_STARTED -> IN_PROGRESS -> DONE | SKIPPED`), advance-booking checklist suggestions (`BR-03.4`), and read-only **Today View** assembly/ranking (`TodayTimelineProjection` combining active leg context, UTC-sorted items, timezone dividers, Transit & Luggage Gaps, and nearest `Backup` candidates). | Keeps checklist CRUD decoupled from heavy `TripPlan` structural locks while referencing `(trip_id, scope_id, owner_account_id)` via composite FK. |
| **`modules/trips/`** | Expands `TripStatus` transitions beyond `EXPLORING <-> PLANNING`: `trip.activate` (`<= 24h` pre-start gate), `trip.complete`, `trip.cancel`, `trip.archive` / `trip.restore` (`previous_status`), `trip.update_boundaries` (`BR-ST08`), `trip.settings.update` (Yellow warning thresholds), and system-invoked `apply_due_lifecycle_transition` (used by `JOB-01` worker). | Preserves `ck_trips_no_delete_while_active` and immutable `COMPLETED`/`CANCELLED` terminal rule (`BR-ST09`). |
| **`modules/finance/`** | Persists `BudgetBookingCommitment` records linked to `Booking` and `BudgetEstimateItem`, keeping `CurrentForecast` strictly synchronized via `upsert_booking_commitment()` (`BR-07.13`, `AC-07.7`) with zero double-counting and zero mutation of `InitialTargetBaseline`. | Ready for `R1.3` `Expense`/`Refund` actuals (`ActualSpending`) and "Log to Expenses" CTA hook from Live Transport Switch. |
| **`modules/places/`** | Additive metadata columns (`requires_advance_booking`, `advance_booking_lead_days`, `suggested_duration_minutes`, `peak_hours_json`) plus offline/online segment travel-time lookup reusing `ADR-008` `RoutingEstimatorProvider` + `HaversineRoutingEstimator`. | Zero vendor key exposure; full offline degradation. |
| **`modules/sync/`** | Expands `SUPPORTED_SYNC_PROTOCOL_VERSIONS` to `{1, 2, 3}` (recommended — see §3 & §10), registers all R1.2 `SyncCommandType`s in `R1PolicyAuthorizer`, routes two-phase preview/apply commands (`409 REPREVIEW_REQUIRED`), and emits `sync_changes` rows for system-triggered lifecycle transitions. | Preserves `v1` and `v2` expand/contract compatibility verbatim. |
| **`platform/outbox.py` & `worker.py`** | Executes `JOB-01` periodic lifecycle catch-up sweeper, boundary transition handlers, `sync_changes` compaction (`< pg_snapshot_xmin`), operational queue/idempotency retention purge, and `tzdb_version` upgrade audit under [ADR-007](adr/007-transactional-outbox-and-background-jobs.md). *(Irreversible 30-day soft-deleted Trip/Account hard-purge coordinates with Vault object deletion and is explicitly deferred to `R1.3` / `DOC-01`.)* | Emits notification cancellation/schedule outbox intents consumed by `R1.3`/`R2` reminder modules. |

---

## 3. API & Sync Protocol Contract (`v3` Expand/Contract Proposal)

### 3.1. Why `protocol_version = 3` Is Recommended

`GET /api/v1/sync/snapshot?protocol_version=2` computes a deterministic RFC 8785 JCS SHA-256 checksum over a locked 12-key object (`sync-v2-contract.md` §4). Adding new top-level synced entity collections (`schedule_items`, `bookings`, `trip_lodgings`, `checklist_items`, plus minimal tombstones) requires bumping to **`protocol_version = 3`** (`SUPPORTED_SYNC_PROTOCOL_VERSIONS = {1, 2, 3}`):

- **`v1` & `v2` preserved**: Existing `v1` and `v2` clients continue working untouched during rolling upgrades; sending an R1.2 command on `protocol_version < 3` fails closed with **`426 SYNC_PROTOCOL_UNSUPPORTED`** (`supported_versions: [3]`).
- **`v3:<commit_xid>:<change_seq>` Silent-Skip Guard**: Sending a non-zero `v1` or `v2:` cursor to `GET /api/v1/sync/changes?protocol_version=3` fails closed with **`410 SYNC_CURSOR_EXPIRED`** (`resync_required: true`, attaching safe pending `entitlement_events` and `next_control_cursor`), forcing one JCS-verified `v3` snapshot swap so upgraded clients can never skip earlier R1.2 entities.
- **System-Initiated `sync_changes` Rows**: Worker-driven trip lifecycle transitions emit `sync_changes` rows with `entity_type = 'trip'`, monotonic `entity_version`, and a deterministic system `origin_operation_id` (`sys:trip.lifecycle:<trip_id>:<target_status>:<version>`) that never collides with client UUIDs while advancing cursors cleanly under `xid8 < safe_xmin`.

### 3.2. Authoritative Sync Commands (`POST /api/v1/sync/commands`)

All writes execute inside one `SqlAlchemyUnitOfWork` under `IdempotencyService` (`UNIQUE(actor_id, operation_id)`, `180`-day retention, `120`-day offline command cutoff) locking `SELECT ... FROM public.trips WHERE id = :trip_id FOR UPDATE` to prevent cross-aggregate deadlocks.

| Command Type | `entity_type` | `base_version` | Additional Guards & Multi-Entity Side Effects | Conflict / Validation Behavior |
| --- | --- | --- | --- | --- |
| `schedule.item.create` / `update` / `delete` | `schedule_item` | `null`/`0` or `item.version` | `expected_versions.plan_revision?`; `create` enforces `<= 1,000` items; `delete` marks linked wishlist item `UNSCHEDULED`/`BACKUP` (never deletes place); `HARD_BOOKING` delete rejected (must cancel booking); **increments `trip_plans.plan_revision` and atomically refreshes `trip_plans.schedule_items_json` compatibility projection** (emitting both `schedule_item` and `trip_plan` in `affected_entities`) | `409 VERSION_CONFLICT` (`server_bundle`); `422 SCHEDULE_ITEM_LIMIT_EXCEEDED` / `HARD_BOOKING_PROTECTED` |
| `schedule.item.set_status` / `pin_toggle` | `schedule_item` | `item.version` | `set_status` updates `execution_status` (`PLANNED`/`DONE`/`SKIPPED`) after verifying active `leg_key` under locked `trip_plan` (does not alter structural preview inputs; preserved across surviving `v2` structural diffs); `pin_toggle` (`FLEXIBLE <-> PINNED`, never alters `HARD_BOOKING`) **increments `trip_plans.plan_revision`** and refreshes `trip_plans.schedule_items_json` because fixity affects structural/ripple preview hashes | `409 VERSION_CONFLICT`; repeating same status idempotent on replay |
| `schedule.ripple_shift.apply` | `trip_plan` | `plan.plan_revision` | Two-phase `rule_set_version` (`execution-rules/v1`), `preview_input_hash`, optional server-signed `preview_token`, `decisions` (`SKIP_TO_BACKUP` / `SHORTEN` / `KEEP_NEEDS_REVIEW`); updates normalized `schedule_items`, refreshes `trip_plans.schedule_items_json`, and emits `trip_plan` + mutated `schedule_item` rows | **`409 REPREVIEW_REQUIRED`** with fresh `server_bundle` & `impact_preview`; zero partial apply; never shifts `PINNED` or `HARD_BOOKING` |
| `schedule.disruption.apply` | `trip_plan` | `plan.plan_revision` | Two-phase preview hash + trigger (`DELAY`/`CANCELLATION`/`PLACE_CLOSED`/`BAD_WEATHER`) + explicit per-item actions (`SHORTEN`/`SKIP_TO_BACKUP`/`DEFER`/`SWAP_BACKUP`); updates normalized `schedule_items`, refreshes compatibility projection, emits `trip_plan` + mutated `schedule_item` rows | **`409 REPREVIEW_REQUIRED`** on revision/hash drift; locks all `HARD_BOOKING`s |
| `schedule.transport.switch` | `trip_plan` | `plan.plan_revision` | Two-phase preview hash + segment/transit ID + new mode + optional real-time cost + optional `apply_ripple_shift` + mandatory `confirm_hard_booking_detach` (`EC-06.4`); atomically updates normalized rows + `trip_plans` projections + `trip_budget` | **`409 REPREVIEW_REQUIRED`**; emits `schedule_item`, `trip_plan`, optional `booking` + `trip_budget` updates atomically |
| `booking.upsert` / `booking.cancel` | `booking` | `null`/`0` or `booking.version` | Atomic write of authoritative `public.bookings` + linked `HARD_BOOKING` row(s) in `public.schedule_items` + `BudgetBookingCommitment` update (`CurrentForecast` replacement, `AC-07.7`), **incrementing `trip_plans.plan_revision`** and refreshing `trip_plans.{bookings_json, schedule_items_json}` atomically; emits `booking`, `schedule_item`, `trip_plan`, and `trip_budget` in `affected_entities` | `409 VERSION_CONFLICT` (`server_bundle`); `422 BOOKING_LINKED_TO_INCLUDED_TRANSIT` |
| `needs_review.resolve` | `trip_plan` | `plan.plan_revision` | Resolves `OPEN -> RESOLVED` (`REATTACH` / `EDIT` / `MARK_CANCELLED`) with audit event (`NFR-12`) | `409 VERSION_CONFLICT` / `422 HARD_BOOKING_REATTACH_INVALID` |
| `lodging.upsert` / `lodging.delete` | `trip_lodging` | `null`/`0` or `lodging.version` | Validates target `leg_key` belongs to `plan_id` and `check_out >= check_in` | `409 VERSION_CONFLICT` |
| `checklist.item.create` / `update` / `set_status` / `delete` | `checklist_item` | `null`/`0` or `item.version` | `DONE` never auto-promotes `HardBooking` (`BR-06.2`); enqueues outbox reminder-cancellation intent (`BR-08.9`) | `409 VERSION_CONFLICT` (`server_snapshot`, zero silent LWW) |
| `trip.activate` / `trip.complete` / `trip.cancel` / `trip.archive` / `trip.restore` | `trip` | `trip.version` | `activate`: enforces real dates/timezones (`AC-ST01`) and `start_at_utc - now <= 24h` (`BR-ST02`); `cancel`/`archive` enqueue reminder-stop outbox intents; `restore` restores exact `previous_status` | `409 VERSION_CONFLICT`; `422 TRIP_ACTIVATION_WINDOW_CLOSED` / `TRIP_TERMINAL_STATE` |
| `trip.update_boundaries` / `trip.settings.update` | `trip` | `trip.version` | `update_boundaries`: blocks changing `start_at_utc` when `ACTIVE` (`BR-ST08`), blocks shortening `end_at_utc` across unhandled future `HardBooking`s (`AC-ST05`), supersedes old lifecycle schedule; `settings.update`: validates thresholds (`15–300m`, `2–12h`) | `409 VERSION_CONFLICT`; `422 HARD_BOOKING_OUTSIDE_TRIP_WINDOW` |

### 3.3. Read & Non-Mutating Phase-1 Preview HTTP Endpoints

- `POST /api/v1/trips/{trip_id}/schedule/ripple-shift/preview`
- `POST /api/v1/trips/{trip_id}/schedule/disruption/preview`
- `POST /api/v1/trips/{trip_id}/schedule/transport-switch/preview`
- `GET /api/v1/trips/{trip_id}/today` *(optional server projection; mobile Today View renders primarily from local SQLCipher for `<= 2s` offline SLA)*
- `GET /api/v1/trips/{trip_id}/schedule`, `GET /api/v1/trips/{trip_id}/bookings`, `GET /api/v1/trips/{trip_id}/lodgings`, `GET /api/v1/trips/{trip_id}/checklist`, `GET /api/v1/trips/{trip_id}/conflicts`

---

## 4. Offline SQLCipher Persistence (`v2 -> v3`) & Recovery

1. **Non-Destructive Local Migration (`LOCAL_ACCOUNT_SCHEMA_VERSION: 2 -> 3` in `apps/mobile/src/platform/sync/syncStore.ts`)**:
   - Executes inside one `BEGIN IMMEDIATE` SQLCipher transaction (`WAL` + `synchronous = FULL` + `foreign_keys = ON`):
     - Rebuilds `pending_operations` and `sync_conflicts` `CHECK` constraints to accept `sync_protocol_version IN (1, 2, 3)` and all R1.2 `entity_type` / `command_type` values while preserving every queued pre-upgrade `v1` and `v2` operation verbatim with its original `sync_protocol_version` (preventing `409 IDEMPOTENCY_MISMATCH`).
     - Adds `server_schedule_items`, `server_bookings`, `server_trip_lodgings`, `server_checklist_items` + matching `staging_snapshot_*` tables for atomic `410` snapshot swaps.
     - Adds `sync_meta` clock-anchor keys (`clock_anchor_server_utc`, `clock_anchor_monotonic_ms`, `clock_anchor_epoch_id`, `clock_anchor_wall_utc`, `clock_anchor_state`, `last_known_effective_state`) and sets `protocol_upgrade_resync_required = "1"` so first R1.2 sync performs a JCS-verified `v3` snapshot swap before polling `v3` changes.
2. **Offline Optimistic Execution & Pre-Image Preservation**:
   - Pure-TS Hermes-safe mirrors (`apps/mobile/src/domain/{schedule,time}/`, zero `node:*` / `Buffer.`) evaluate Red/Yellow conflicts, `previewRippleShiftTs()`, `previewDisruptionRecoveryTs()`, `previewTransportSwitchTs()`, and `computeEffectiveTripStateTs()` identically to Python (validated in CI via shared `contracts/conformance/execution-v1.json`).
   - Two-phase offline commands store pre-images in `local_structure_preimages`, apply optimistically to SQLCipher, and preserve committed-lifecycle markers across partial pulls and `410` snapshots (extending the verified `R1.1-B6` invariant).
   - On `409 REPREVIEW_REQUIRED` or `409 VERSION_CONFLICT`, downstream dependent ops on the same aggregate block behind the `Conflict` head op without blocking unrelated trips or checklists.
3. **Offline Effective State, Boot-Epoch Anchoring & Restart/Reboot Recovery**:
   - Monotonic readings are **never** compared across different OS boot or process clock epochs. `sync_meta` persists a structured anchor `{ server_time_utc, monotonic_ms, clock_epoch_id, wall_clock_at_anchor_utc, anchor_state }` plus `last_known_effective_state`:
     - **Clock-Epoch Identity (`clock_epoch_id`)**: On native Android, a lightweight native bridge exposes `Settings.Global.BOOT_COUNT` paired with `SystemClock.elapsedRealtime()` (`clock_epoch_id = "android-boot:<boot_count>"`), remaining valid across app `am force-stop` restarts within the same OS boot and invalidating deterministically on physical device reboot (`BOOT_COUNT` `N -> N + 1`). On host/non-native runtimes without OS boot-count access, `clock_epoch_id` is a per-process random UUID paired with `performance.now()`, invalidating deterministically on every process restart.
     - **Refresh on Sync**: Every authenticated server response (`sync` / `bootstrap`) refreshes the anchor from the authoritative server UTC clock and sets `anchor_state = "ANCHORED"`.
     - **Same-Epoch Anchored Evaluation**: Only when `current_clock_epoch_id === stored.clock_epoch_id` AND `current_monotonic_ms >= stored.monotonic_ms`, compute `anchored_now_utc = server_time_utc + (current_monotonic_ms - stored.monotonic_ms)`. If `|device_wall_clock_utc - anchored_now_utc| > 15 minutes`, render a non-blocking clock-skew warning banner while evaluating `effective_state` strictly from `anchored_now_utc`.
     - **Post-Restart / Post-Reboot Invalidated Fallback (`UNANCHORED_OFFLINE`)**: Whenever `clock_epoch_id` changes (physical reboot or process restart without boot-epoch continuity) or `current_monotonic_ms < stored.monotonic_ms`:
       1. Immediately invalidate `stored.monotonic_ms` (zero cross-epoch subtraction) and persist `anchor_state = "UNANCHORED_OFFLINE"`.
       2. Evaluate provisional offline time strictly forward as `provisional_now_utc = max(device_wall_clock_utc, last_server_time_utc)` and enforce monotonic `effective_state` progression (never regressing `ACTIVE -> PLANNING` or `COMPLETED -> ACTIVE`).
       3. If `device_wall_clock_utc < last_server_time_utc - 15 minutes`, flag a backward clock-skew warning and pin provisional time to `last_server_time_utc`.
       4. Display a non-blocking `"Offline time unverified since restart — will re-sync on reconnect"` indicator while keeping Today View and offline writes usable; re-anchor automatically to `ANCHORED` on the next authenticated server response. Server time remains strictly authoritative for `BR-ST10` locks and `trip.activate` `24h` gates on reconnect.

---

## 5. Date/Time (`TIME-01`) & Fixed-Instant Protection Rules

1. **Basis Immutability Across Shifts & Disruptions**:
   - `FIXED_INSTANT` items (flights, trains, confirmed transit `HardBooking`s, trip activation boundaries) store authoritative `utc_instant`, `iana_timezone`, `original_local_date/time`, `offset_at_confirmation_seconds`, and `tzdb_version`. Ripple Shift and Disruption Recovery **never** alter `utc_instant` or shift `FIXED_INSTANT` items.
   - `FIXED_LOCAL` items (hotels, dinners, museums, flexible/pinned visits) resolve wall-clock times via `probe_local_time()` / `resolve_local_time()`. If a Ripple Shift pushes a `FIXED_LOCAL` item into a DST spring-forward gap (`NONEXISTENT_LOCAL_TIME`) or fall-back fold (`AMBIGUOUS_LOCAL_TIME`), preview fails closed (`UNRESOLVED_DST_TIME`) and prompts for explicit policy (`NEXT_VALID` / `SHIFT_FORWARD` / `EARLIER` / `LATER`).
   - `RELATIVE_DAY` items (undated `Planning` trips) remain strictly without fabricated UTC instants; Today View displays pre-dated mode banner until `plan.dates.materialize` commits real dates (`AC-ST01`).
2. **Chronological Ordering, Midnight Spans & Date-Line Crossings**:
   - Today View and conflict evaluation sort strictly by `utc_instant` (derived UTC for `FIXED_LOCAL`, authoritative UTC for `FIXED_INSTANT`), render explicit timezone-change dividers after zone-crossing transits, project `> 24:00` midnight-crossing activities onto the next morning cleanly, and remain 100% invariant to device timezone (`Pacific/Pago_Pago` to `Pacific/Kiritimati`).
3. **`tzdb_version` Upgrade Audit (`JOB-01`)**:
   - Whenever the backend container's `tzdata.IANA_VERSION` advances, a periodic `JOB-01` sweep runs `audit_tzdb_upgrade()` non-destructively across materialized `FIXED_LOCAL` / `FIXED_INSTANT` events and flags affected trips for reminder rescheduling / user review without silently mutating stored records.

---

## 6. PostgreSQL 17 Data-Model & Additive Migration Proposals (`0008`+)

All migrations chain cleanly off **`20261209_0007`**, are owned by `tp_migrator`, follow expand -> migrate -> contract, update `schema_manifest.json` in the same commit, preserve an acyclic RLS DAG (`child -> trips -> trip_memberships -> ∅`), revoke `DELETE` from `tp_app` on synced domain tables (soft tombstones only), and verify 2x upgrade/downgrade reversibility + zero Alembic metadata drift in Postgres 17 CI.

| Proposed Migration | Scope & Schema Changes | Constraints, Indexes & RLS |
| --- | --- | --- |
| **`0008_job01_worker_lifecycle_foundation`** *(in `R1.2-B0` — unimplemented; predecessor/design gates satisfied, bounded assignment prepared)* | • Provision dedicated third role `tp_worker` (`NOSUPERUSER`, `NOBYPASSRLS`, zero default privileges) using the Candidate 1 model approved in `JOB-01` (`28be72d`, [ADR-007](adr/007-transactional-outbox-and-background-jobs.md): 5 `tp_migrator`-owned `SECURITY DEFINER` SQL functions with zero direct table access on `trips`, `trip_plans`, `sync_changes`, `sync_watermarks`, `idempotency_records`, `places`, `account_sessions`, `accounts`, `trip_wishlist_items`, or future `vault_*`).<br>• Expand `outbox_messages.status` & `job_records.status` `CHECK` constraints to allow `CANCELLED` (and `DISCARDED` on `job_records` for operator-resolved DLQ rows, with `cancelled_at` / `resolved_at` state invariants).<br>• Add `public.job_schedules` table (`schedule_key UNIQUE`, `job_type`, `interval_seconds`, `next_run_at`, `last_run_at`, `lease_token`, `lease_expires_at`, `enabled`) for leader-safe periodic sweepers.<br>• Add `public.trips.previous_status` (`CHECK (previous_status IN ('COMPLETED','CANCELLED'))`), `public.trips.alert_settings_json` (`JSONB NOT NULL DEFAULT '{}'`), and partial index `ix_trips_lifecycle_due` on `trips(status, start_at_utc, end_at_utc) WHERE deleted_at IS NULL AND status IN ('PLANNING','ACTIVE')`. | • Zero `BYPASSRLS` on `tp_app` or `tp_worker`.<br>• Strict state-invariant `CHECK`s matching `0002` style.<br>• `job_schedules` accessible strictly to `tp_worker`; zero user PII. |
| **`0009_r1_2_solo_execution_tables`** *(in `R1.2-B2`; B1 is pure domain/conformance only)* | • **`public.bookings`**: `(id PK, plan_id FK -> trip_plans, trip_id, scope_id, owner_account_id, booking_key, title, is_hard_booking, target_kind, target_id, time_basis, scheduled_day, start_utc, end_utc, local_date, local_time, iana_timezone, offset_seconds, tzdb_version, check_in_buffer_minutes, provider_name, confirmation_ref_encrypted_or_redacted, source_amount_minor BIGINT, source_currency CHAR(3), converted_trip_minor BIGINT, fx_snapshot_id FK -> fx_rate_snapshots, linked_estimate_key, free_cancellation_deadline_utc, status IN ('ACTIVE','NEEDS_REVIEW','CANCELLED'), version, deleted_at)`.<br>• **`public.schedule_items`**: `(id PK, plan_id FK, trip_id, scope_id, owner_account_id, item_key, kind IN ('SINGLE_PLACE','FREE_REST','COMPOSITE_TOUR'), fixity IN ('FLEXIBLE','PINNED','HARD_BOOKING'), execution_status IN ('PLANNED','DONE','SKIPPED'), schedule_status IN ('SCHEDULED','UNSCHEDULED','NEEDS_REVIEW'), leg_key, day_trip_key, day_index, start_minute, end_minute, time_basis, start_utc, end_utc, iana_timezone, title, notes, place_id FK -> places, child_place_ids_json, meals_included, booking_id FK -> bookings, segment_transport_json, dismissed_warnings_json, version, deleted_at)`.<br>• **`public.trip_lodgings`**: `(id PK, plan_id FK, trip_id, scope_id, owner_account_id, leg_key, name, address, latitude, longitude, check_in_local_date/time, check_out_local_date/time, iana_timezone, estimated_minor BIGINT, booking_id FK -> bookings, notes, version, deleted_at)`.<br>• **`public.checklist_items`**: `(id PK, trip_id, scope_id, owner_account_id, title, status IN ('NOT_STARTED','IN_PROGRESS','DONE','SKIPPED'), phase, due_date DATE, notes, linked_place_id FK -> places, linked_booking_id FK -> bookings, version, deleted_at)`.<br>• Additive columns: `trip_legs.transport_settings_json`; `places.{requires_advance_booking, advance_booking_lead_days, suggested_duration_minutes, peak_hours_json}`.<br>• Expand `public.sync_changes` `ck_sync_changes_entity_type` with `'booking'`, `'schedule_item'`, `'trip_lodging'`, `'checklist_item'`.<br>• Deterministic in-migration backfill (`trip_plans.{bookings_json, schedule_items_json}` -> `public.bookings` / `public.schedule_items`, reversible on `downgrade()`). | • Every trip-scoped table anchors via composite FK `(trip_id, scope_id, owner_account_id) REFERENCES public.trips(id, scope_id, owner_account_id) ON DELETE RESTRICT` and acyclic `tp_app` RLS.<br>• Monetary fields strictly `BIGINT` (`>= 0`); `check_in_buffer_minutes >= 0`; `day_index BETWEEN 1 AND 90`.<br>• Partial unique indexes on active `(plan_id, item_key)` and `(plan_id, booking_key)` `WHERE deleted_at IS NULL`.<br>• Authoritative source-of-truth & mixed `v2`/`v3` synchronization rules strictly enforced per §6.1 below. |

### 6.1. Authoritative Representation, Backfill & Mixed `v2`/`v3` Write Coordination (Zero Dual Authorities)

When Option 1 (normalized `public.bookings` and `public.schedule_items`) is adopted in Migration `0009`, `trip_plans.bookings_json` and `trip_plans.schedule_items_json` MUST **never** act as a second independent authority:

1. **Single Authoritative Source of Truth**:
   - **`public.bookings` and `public.schedule_items` are strictly authoritative** for all reads, domain invariant checks, structural previews, and writes.
   - **`trip_plans.bookings_json` and `trip_plans.schedule_items_json` are strictly server-derived, read-only `v2` compatibility projections** regenerated deterministically inside the same transaction whenever authoritative rows change (scheduled for removal only in a later contract phase after `v2` clients retire).
2. **Deterministic Migration Backfill & Reversible Downgrade (`0009`)**:
   - `upgrade()` backfills every existing row in `trip_plans.bookings_json` -> `public.bookings` (`version = 1`) and `trip_plans.schedule_items_json` -> `public.schedule_items` (`version = 1`) using deterministic UUIDv5 IDs derived from `(plan_id, booking_key | item_key)`, preserving exact ordering, `fixity`, `target_kind`, `target_id`, `scheduled_day`, and `status`, and asserts row-count and canonical projection parity before committing.
   - `downgrade()` re-projects active `public.bookings` and `public.schedule_items` back into `trip_plans.{bookings_json, schedule_items_json}` prior to dropping the normalized tables.
3. **Unified Locking & Coordination Across Both Writer Families**:
   - Every `v2` and `v3` writer acquires **`SELECT ... FROM public.trips WHERE id = :trip_id FOR UPDATE`** followed by **`SELECT ... FROM public.trip_plans WHERE trip_id = :trip_id FOR UPDATE`** (consistent lock ordering, zero deadlocks).
   - **Existing `v2` Structural & Materialization Writers (`trip.finalize_route`, `plan.structure.apply`, `plan.dates.materialize`)**:
     - `ItineraryRepository` loads `TripPlan.bookings` and `TripPlan.schedule_items` strictly from authoritative `public.bookings` and `public.schedule_items` (never from `trip_plans.*_json`).
     - After running pure domain logic, the repository diffs resulting bookings/items against existing normalized rows by stable `booking_key`/`item_key`: inserts new rows (`version = 1`), updates mutated rows (incrementing `version` while **preserving R1.2-only execution metadata** such as `execution_status`, `notes`, `dismissed_warnings_json`, and `segment_transport_json` on surviving rows), soft-tombstones removed rows (incrementing `version` and setting `deleted_at`), atomically re-projects `trip_plans.{bookings_json, schedule_items_json}` from the updated normalized rows, increments `trip_plans.plan_revision`, and emits `sync_changes` rows for **`trip_plan` AND every created/updated/tombstoned `booking` and `schedule_item`** sharing `origin_operation_id` and `commit_xid`.
   - **New `v3` Item, Booking & Execution Writers**:
     - **Plan-Coupled / Preview-Impacting Commands** (`booking.upsert/cancel`, `schedule.item.create/update/delete`, `schedule.item.pin_toggle`, `schedule.ripple_shift.apply`, `schedule.disruption.apply`, `schedule.transport.switch`, `needs_review.resolve`): validate `item.version`/`booking.version` (and `base_version = plan_revision` + `preview_input_hash` on two-phase commands), mutate authoritative normalized rows (incrementing row `version`), **increment `trip_plans.plan_revision`** (guaranteeing any stale concurrent `v2` structural/materialization command fails closed with **`409 REPREVIEW_REQUIRED`** rather than overwriting newer bookings or schedule edits!), atomically re-project `trip_plans.{bookings_json, schedule_items_json}`, and emit both the mutated normalized entity `sync_changes` row(s) and the updated `trip_plan` `sync_changes` row in `affected_entities`.
     - **Pure Execution-Only Toggles** (`schedule.item.set_status` `PLANNED <-> DONE | SKIPPED`, `dismissed_warnings_json` — fields excluded from `PreviewStructureChange` inputs): validate `item.version` and confirm the row and its `leg_key` remain active under the locked `trip_plan` (returning `409 VERSION_CONFLICT` if a concurrent `v2` structural edit moved/tombstoned the item), increment `schedule_items.version`, and emit the `schedule_item` `sync_changes` row without forcing unnecessary `plan_revision` invalidation (and surviving rows retain `execution_status` across `v2` structural diffs).

---

## 7. Mobile Flows, State Matrix, Accessibility & Error States

### 7.1. Expo Router Screen Tree (`apps/mobile/app/trips/[tripId]/`)

- `today/index.tsx` — **Today View (Live Trip Mode)**: UTC-ordered timeline, active leg & timezone banner, current/next highlight, one-handed Done/Skip/Defer/Backup-Swap actions, quick Ripple Shift & Disruption FAB/bar, Transit & Luggage Gap cards.
- `schedule/index.tsx` — **Daily Itinerary & Lodging Manager**: Day-by-day view across legs, Single/Free/Composite item editor, multi-lodging cards, 3-tier transport settings, inline Red Error & Yellow Warning conflict cards with "Got it, dismiss" (Yellow only).
- `schedule/ripple-shift.tsx` — **Ripple Shift Preview & Apply**: Delta picker (`+/-15m..+4h`), locked `PINNED`/`HARD_BOOKING` barrier indicators, Red Error resolution options (`Cancel`, `Shorten/Skip -> Backup`, `Apply with Needs Review`).
- `schedule/disruption.tsx` — **Manual Disruption & Live Transport Switch Preview**: `Delay`/`Cancellation`/`Place Closed`/`Bad Weather` review of remaining day + transport mode swap with travel-time, cost delta, optional real-time price, and `HardBooking` detach confirmation.
- `bookings/index.tsx` — **Bookings & Needs Review Center**: Create/edit/cancel `HardBooking`s (linking to estimates & showing `CurrentForecast` impact), resolve parked `NeedsReviewEntry` items cleanly.
- `checklist/index.tsx` — **Solo Checklist**: Filter by phase/status, advance-booking suggestions, one-tap status progression (`NOT_STARTED -> IN_PROGRESS -> DONE | SKIPPED`), explicit notice that checking Done does not auto-create a `HardBooking`.

### 7.2. Mobile Screen State Matrix & Accessibility Rules

| Screen / Flow | `loading` | `empty` | `error` | `offline` | `pending sync` / `synced` | `conflict` / `degraded` |
| --- | --- | --- | --- | --- | --- | --- |
| **Today View** | Local SQLCipher hydration (`<= 2s` offline) | *"No scheduled items for today"* + CTAs (*Add activity*, *Pick from Backup*) | Typed RFC 9457 banner keeping cached SQLCipher timeline visible | Full offline execution + `[OFFLINE]` chip + local `effective_state` | `[...] Pending sync` -> `[OK] Synced` | Clock-skew warning banner (`> 15m` drift); fallback anchor chip when GPS unavailable (`EC-06.5`); `Conflict` badge precedence. |
| **Schedule & Conflict Engine** | Local SQLCipher read | *"Start building Day 1"* + *Add place / Free block / Tour* | `422 SCHEDULE_ITEM_LIMIT_EXCEEDED` preserves all existing items & guides cleanup | Full offline edit + local TS conflict evaluation | Non-color-only sync badge | Non-dismissible **`[ERROR]` Red** chips (Closed / Overlap / HardBooking) + dismissible **`[WARN]` Yellow** chips (Peak / Long travel / Dense). |
| **Ripple Shift / Disruption / Transport Switch** | Server preview or instant local TS preview | *"No flexible items remaining to shift"* | Blocking error list disabling Apply | *"Offline preview — server revalidates on reconnect"* + queues intent | Queued with pre-image | **`409 REPREVIEW_REQUIRED`** preserves draft decisions with fresh server impact diff (`Re-apply` or `Discard`). |
| **Bookings & Needs Review** | Local SQLCipher read | *"No bookings yet"* + *Add booking* | `422 BOOKING_LINKED_TO_INCLUDED_TRANSIT` explains main-ticket inclusion | Offline create/edit queued; `CurrentForecast` updated optimistically | Sync badge per booking | Open `Needs Review` counter badge; explicit resolution actions; never hides unresolved `HardBooking` issues. |
| **Checklist** | Local SQLCipher read | *"No checklist items"* + *Add item* / suggested advance-booking items | RFC 9457 error banner + retry | Full offline CRUD & status toggle | Sync badge per item | `409 VERSION_CONFLICT` surfaces both local & server states (`Keep mine` / `Keep server`) with zero silent LWW. |

- **Accessibility & `200%` Font Scaling (`ADR-002`, `NFR-25`–`NFR-28`)**: Every R1.2 screen MUST use `fontLayout.ts` / `ScalablePrimitives.tsx` (`sans-serif`, omitted fixed `lineHeight`, zero column-axis `flexShrink: 1`, `>= 48dp` touch targets, `SafeAreaProvider`), English `src/i18n/en.ts` copy, non-color-only status/severity icons + text labels (never red/yellow dots alone), verbatim Unicode preservation, and host RNTL `200%` tests on `360dp` and `407dp` plus physical Android verification in `R1.2-B6`.

---

## 8. Security, Privacy & Observability

1. **Authorization & RLS Isolation (`ADR-003`, `ADR-006`)**:
   - Every new read/preview/sync action registers explicitly in `R1PolicyAuthorizer` (`modules/accounts/domain/policies.py`) with `trips:read` / `trips:write` / `places:read` scopes (deny-by-default for unknown actions).
   - All R1.2 routes wrap inside `ProtectedRouteGate` (`LOCKED_REAUTH_REQUIRED` fails closed with zero Schedule/Booking/Checklist PII exposed) and inherit Android `FLAG_SECURE`, `allowBackup="false"`, and SQLCipher full-DB encryption.
   - Booking confirmation references and personal notes are **never** logged, never placed in Prometheus labels, never persisted in `idempotency_records.response_payload`, and never placed in push/reminder payloads (`NFR-32`, `BR-08.6`).
2. **Auditability (`NFR-12`, `FND-07`)**:
   - Append-only `audit_events` inside the same UoW for every `Booking` create/update/cancel, `NeedsReview` resolution, `Ripple Shift`, `Disruption`, `Live Transport Switch`, and manual or worker-driven `Trip` lifecycle transition (`actor_type = 'system'`, `actor_id = 'sys:trip_lifecycle_worker'`).
   - Extend `ALLOWED_AUDIT_METADATA_KEYS` (`platform/audit.py`) strictly with non-PII bounded keys if needed (e.g., `transition_trigger`, `affected_count`, `tzdb_version`) — never free-text titles or confirmation numbers.
3. **Observability (`FND-11`, `JOB-01`)**:
   - Maintain total Prometheus TSDB series `< 10,000` (`prometheus_tsdb_head_series`); zero `trip_id`, `booking_id`, `item_id`, or `job_id` metric labels.
   - Add bounded worker/lifecycle gauges validated in `JOB-01` (`job_dead_letter_count`, `job_leased_active`, `job_scheduled_future`, `trip_lifecycle_overdue_count`, `trip_lifecycle_transition_lag_seconds`) and alert rules (`tp-worker-target-down`, persistent DLQ backlog, overdue trip lifecycle transitions).

---

## 9. Small Implementation Batches (Max WIP = 2)

```mermaid
flowchart LR
  B0["R1.2-B0\nAccepted JOB-01 Promotion,\nWorker Foundation &\nMigration 0008"] --> B1["R1.2-B1\nPure Execution Domain\n(Conflicts, Ripple, Disruption)\n& TS Conformance"]
  B1 --> B2["R1.2-B2\nMigration 0009, Backend\nSchedule/Booking/Lodging/\nChecklist & Sync v3"]
  B0 --> B3["R1.2-B3\nTrip Lifecycle Commands,\nWorker Auto-Transitions &\nCompaction/Tzdb Jobs"]
  B2 --> B3
  B2 --> B4["R1.2-B4\nMobile SQLCipher v2->v3,\nSync v3, Offline Preview &\nEffective State Engine"]
  B3 --> B4
  B4 --> B5["R1.2-B5\nMobile Today View, Schedule,\nBookings, Checklist, Ripple\n& Disruption UI"]
  B5 --> B6["R1.2-B6\nPhysical Android E2E,\n200% A11y, Worker Soak &\nR1.2 Sign-Off"]
```

| Batch | Dependencies | Scope & Concrete Deliverables | Explicit Acceptance Checks |
| --- | --- | --- | --- |
| **`R1.2-B0`** *(Prepared; production implementation/acceptance pending)* | R1.1 accepted at `93fdc28`; ADR-007 v1.0 Candidate 1 accepted | Follow [bounded Gemini assignment](r1-2-b0-implementation-prompt.md): role bootstrap/credential wiring, Migration 0008 + five SQL functions/adapters, production queue/scheduler/heartbeat/drain/DLQ/standing metrics, alerts and runbooks. B3 retains enabled business orchestration/APIs; no discovery restart. | Every [B0 checklist](r1-2-b0-acceptance-checklist.md) row: populated 2x migration cycles + zero drift, actual least-privilege/spoofing denials, two-process crash/reclaim + cancel/join + native POSIX SIGTERM proof, all eight JOB-01 invariant replacements, redaction/metrics/operations. Retire spike only after complete replacement and checks. |
| **`R1.2-B1`** | `R1.2-B0` | Promote pure-Python conflict engine (`BR-04.9`/`BR-04.10`), Ripple Shift (`BR-06.4`), Disruption Recovery (`BR-06.8`), Live Transport Switch (`BR-06.5`), and pure-TS Hermes-safe mirrors (`apps/mobile/src/domain/schedule/` + `computeEffectiveTripStateTs()`) + shared `contracts/conformance/execution-v1.json`. | AST layer-boundary check (`test_layer_boundaries.py`), property suites proving `HardBooking` & `PINNED` immutability across 500+ randomized Ripple/Disruption sequences, 100% Python <-> TS conformance parity, zero `node:*`/`Buffer.` in `apps/mobile/src/`. |
| **`R1.2-B2`** | `R1.2-B1` | Migration `0009` (+ deterministic backfill/downgrade + `schema_manifest.json`), `modules/execution/` + extended `modules/itinerary/` (`ItineraryRepository` normalized authority & §6.1 projection sync) + `BudgetBookingCommitment` persistence, Sync `v3` (`v3:<xid>:<seq>` cursor guard, snapshot `v3` JCS checksum), `schedule.*`/`booking.*`/`needs_review.resolve`/`lodging.*`/`checklist.*` commands, preview endpoints, OpenAPI + TS sync. | Postgres 17 integration suite (`0009` 2x populated backfill/downgrade reversibility, acyclic RLS isolation across all new tables, `<= 1,000` item cap, `AC-07.7` anti-double-count forecast replacement, **mixed `v2`/`v3` write & replay suite**: `v3` `booking.upsert`/`schedule.item.create` blocking stale `v2` `plan.structure.apply` with `409 REPREVIEW_REQUIRED`; `v2` structural edit bumping normalized row versions and rejecting stale `v3` writes with `409 VERSION_CONFLICT`; `v2` structural edit preserving `execution_status='DONE'` on surviving rows; `v2` replay parity; bare/`v2` cursor rejected with `410` on `v3`), Ruff, Linux+Windows `mypy`, zero OpenAPI/TS drift. |
| **`R1.2-B3`** | `R1.2-B0`, `R1.2-B2` | `trip.activate` (`<= 24h` gate), `trip.complete`, `trip.cancel`, `trip.archive`/`restore`, `trip.update_boundaries` (`BR-ST08`), `trip.settings.update`, production worker handlers for automatic `PLANNING -> ACTIVE -> COMPLETED` transitions (with outage catch-up + sync emission + audit), `sync_changes` compaction (`< pg_snapshot_xmin`), and `tzdb_version` audit job. | Real Postgres 17 integration tests covering timezone-exact activation (`AC-ST02`), multi-day outage catch-up (`PLANNING -> COMPLETED`), idempotent duplicate sweeps, `ACTIVE` boundary protection (`AC-ST05`), `Archive -> Restore` exact `previous_status`, and zero private-data exposure to `tp_worker` (both unscoped and with spoofed `app.account_id`). |
| **`R1.2-B4`** | `R1.2-B2`, `R1.2-B3` | Non-destructive SQLCipher `2 -> 3` migration (preserving queued `v1`/`v2` ops verbatim), `SyncCoordinator` `v3` snapshot upgrade & rebasing, offline optimistic Ripple/Disruption/Transport/Booking/Checklist mutations, offline `effective_state` with boot-epoch `clock_anchor` & `UNANCHORED_OFFLINE` recovery (§4.3). | Real on-disk SQLite 3 Jest fault suite (`2 -> 3` migration + queued `v2` structural op replay at `protocol_version = 2` with zero `409 IDEMPOTENCY_MISMATCH`, `409 REPREVIEW_REQUIRED` draft preservation, `410` snapshot recovery + deferred replay, `SIGKILL` WAL recovery, scope revocation purge across all `v3` tables, **clock-anchor test suite**: same-epoch wall-clock skew `> 15m`, offline process restart invalidation, simulated `BOOT_COUNT` increment reboot fallback without backward state regression, and reconnect re-anchoring). |
| **`R1.2-B5`** | `R1.2-B4` | Native English screens (`TodayView`, `Schedule`, `RippleShift`, `Disruption & Transport Switch`, `Bookings & Needs Review`, `Checklist`) using `fontLayout.ts`, `ScalablePrimitives.tsx`, and `i18n/en.ts`. | RNTL interaction suites with backend canonicalizer validation (0 `act(...)` warnings), full state matrix, mocked `200%` layout invariants on `360dp`/`407dp`, `tsc --noEmit`, clean Android Hermes bundle export. |
| **`R1.2-B6`** | `R1.2-B5` | Production Android debug & standalone-offline APK builds, full physical Android E2E (offline Today View `<= 2s`, Ripple Shift around `HardBooking`, Disruption recovery, `409 REPREVIEW_REQUIRED`, background `PLANNING -> ACTIVE -> COMPLETED` convergence, force-stop + cold physical reboot `BOOT_COUNT + 1` offline clock-anchor recovery & reconnect re-anchoring, physical font-scale/a11y, `FLAG_SECURE`, zero `logcat`/disk leaks). | Published `engineering/r1-2-execute-solo-evidence.md`, full backend + Postgres 17 + mobile + physical Android pass, `R1.2` sign-off. |

---

## 10. Aligned `R1.2` Design Directions & Remaining Production Gates

The four architectural directions below govern R1.2. R1.1 predecessor acceptance and ADR-007 production-design promotion are settled; B0 implementation remains pending under its bounded assignment. Later batches require their own assignment and acceptance:

1. **Normalized Authoritative Storage with Derived `v2` Projections (`R1.2-B2`)**: Normalized `public.bookings`, `public.schedule_items`, `public.trip_lodgings`, and `public.checklist_items` are the **single authoritative storage** (§6 & §6.1), while `trip_plans.bookings_json` and `trip_plans.schedule_items_json` are strictly server-derived, read-only `v2` compatibility projections refreshed atomically in the same transaction (zero dual authorities).
2. **Dedicated `tp_worker` with Candidate 1 `SECURITY DEFINER` Functions (`R1.2-B0` / `ADR-007`)**: Uses the **Candidate 1** technical recommendation approved in `JOB-01` (`28be72d`, [spikes/job-01-evidence.md](spikes/job-01-evidence.md)) — dedicated `tp_worker` role (`NOSUPERUSER`, `NOBYPASSRLS`, zero default privileges) plus 5 narrow `tp_migrator`-owned `SECURITY DEFINER` SQL functions with zero direct table privileges on `trips`, `trip_plans`, `sync_changes`, `sync_watermarks`, `idempotency_records`, or private tables (`places`, `account_sessions`, `accounts`, `trip_wishlist_items`, future `vault_*`). ADR-007 v1.0 production-design promotion is accepted; Migration 0008 and B0 production verification remain pending. See the [B0 assignment](r1-2-b0-implementation-prompt.md) for the SQL foundation / B3 business-handler boundary.
3. **Sync Protocol `v3` with `v1`/`v2` Compatibility (`R1.2-B2`)**: Bump to `protocol_version = 3` (`SUPPORTED_SYNC_PROTOCOL_VERSIONS = {1, 2, 3}`, `v3:<xid>:<seq>` cursor guard, deterministic JCS `v3` snapshot) while preserving `v1` and `v2` expand/contract compatibility verbatim (§3 & §6.1).
4. **Durable Reminder Hooks in `R1.2`; Delivery & UI in `R1.3`**: `R1.2` persists only durable, generation-aware outbox intent and cancellation hooks (`checklist.done`, `trip.cancelled`, `trip.archived`, `booking.changed`) obeying the `ADR-007` deduplication grammar (`:gen<schedule_generation>`, zero PII), while OS local notification scheduling, delivery, and reminder UI remain strictly in `R1.3`.

## 11. Parallel UX Programme (Independent Gate)

DUX-00 brief/source audit exists. DUX-01 has IA/journey proposals but no low-fi wireframes, validated prototype, usability evidence or Design-ready artifacts. Next design scope: Trips, Trip Overview, Explore/Route Builder, Compare/Finalize, Plan/impact review and Money summary with offline/conflict paths. This may proceed alongside backend B0, with at most two design packages in progress. R1.1 functional acceptance does not close UX acceptance. The existing native/offline/security/money/time/HardBooking contracts remain fixed; MapLibre/Expo upgrades remain separate. Later reviewed English handoff belongs in `engineering/ux/`; ignored local Vietnamese working proposals are neither copied nor published.
