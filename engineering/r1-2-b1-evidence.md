# `R1.2-B1` Execution Domain & Conformance Evidence

- **Prepared:** `2026-12-11` (`Asia/Bangkok`, `+07:00`)
- **Batch Scope:** `R1.2-B1` — Pure Python execution/conflict/Ripple Shift/Disruption Recovery/Live Transport Switch domain, Hermes-safe TypeScript mirrors, effective trip-state parity, shared `execution-v1.json` conformance fixtures, seeded property tests, and architecture/Hermes runtime boundary proofs.
- **Review Status:** **READY FOR INDEPENDENT REVIEW** (not self-accepted; acceptance authority remains with the independent Architect/Reviewer against `engineering/r1-2-b1-acceptance-checklist.md`).

---

## 1. Baseline, Ordered Commits, and Preserved Local State (`B1-SCOPE-01`)

- **Verified Entry HEAD:** `05c6435ae074e9264faecb04546e5e4ea59f5b19` (`R1.2-B0` independently accepted locally per `engineering/r1-2-b0-review-2026-12-11.md`; both P2 findings closed).
- **Ordered `R1.2-B1` Commits (B1-owned paths only, explicit staging):**
  1. `817d6bb9fccc67ecd6fc7e5bdcbe1b95801e85ba` (`2026-12-11 14:22:54 +0700`) — `feat(execution-domain): add R1.2-B1 contract, conflict engine, and effective state mirrors`
  2. `2bd76812af4a87d255288d7d3bd77099cb7c922d` (`2026-12-11 14:33:33 +0700`) — `feat(execution-domain): add Ripple Shift, Disruption, and Transport Switch mirrors`
  3. `b26a31cb412e5f15e42a6efe62b1512728b1f6d5` (`2026-12-11 14:52:08 +0700`) — `test(execution-domain): add execution-v1 conformance fixtures, property, and boundary suites`
  4. Evidence commit — `docs(engineering): add R1.2-B1 execution evidence for review` (tracks only `engineering/r1-2-b1-evidence.md`).
- **Pre-existing Local Work Preserved Untouched and Unstaged:**
  - Modified tracked docs from B0 acceptance reconciliation: `engineering/adr/007-transactional-outbox-and-background-jobs.md`, `engineering/r1-2-b0-acceptance-checklist.md`, `engineering/r1-2-b0-evidence.md`, `engineering/r1-2-execute-solo-implementation-plan.md`.
  - Untracked local planning/review/UX/editor files: `engineering/r1-2-b0-review-2026-12-11.md`, `engineering/r1-2-b1-acceptance-checklist.md`, `engineering/r1-2-b1-implementation-prompt.md`, `engineering/ux/`, `.vscode/`.
  - Gitignored local directories: `docs/`, `.local/` (verified zero tracked paths via `check_repo_hygiene.py`).
- **Scope Exclusions Observed (`0` out-of-scope changes):**
  - No Migration `0009`, ORM/repositories, SQL/RLS changes, FastAPI endpoints/auth wiring, Sync `v3` or `v1`/`v2` changes, SQLCipher/SyncCoordinator/clock-anchor persistence, native boot bridge, worker handlers or enabled recurring schedules, source-mutation outbox hooks, mobile UI/components/tokens/assets/navigation, `DUX-02` edits, SDK/dependency upgrades, cloud/ADB/device operations, or Money/Vault prototype retirement.

---

## 2. Deliverables & Key Implementation Decisions

1. **Internal Domain Contract:** [r1-2-b1-domain-contract.md](r1-2-b1-domain-contract.md) defines `execution-rules/v1` types, canonical serialization, deterministic finding/effect/diagnostic ordering, Red/Yellow semantics, effective trip-state parity, preview-hash envelope rules, and canonical error codes.
2. **Pure Python Execution Domain (`backend/src/travel_partner/modules/itinerary/domain/`):**
   - [execution_types.py](../backend/src/travel_partner/modules/itinerary/domain/execution_types.py): immutable typed dataclasses, strict validators, `GeoPoint` (canonical decimal strings, zero floats in RFC 8785 JCS), `SourceRevisions`, `TripWarningSettings`, `WarningDismissal`, `PlaceAvailability`, `PlaceOpeningOverride`, `TravelEstimate`, `BookingSnapshot`, `ExecutionScheduleItem`, `BackupCandidate`, `ExecutionScheduleContext`, ASR-14 `<= 1,000` cap (`SCHEDULE_ITEM_LIMIT_EXCEEDED`), pure adapters (`execution_context_from_dict`, `adapt_trip_plan_snapshot`), ADR-005 Money/FX conversion, and RFC 8785 JCS SHA-256 reuse (`compute_jcs_sha256`).
   - [execution_conflicts.py](../backend/src/travel_partner/modules/itinerary/domain/execution_conflicts.py): `evaluate_schedule_conflicts`, `resolve_execution_item`, `make_conflict_finding`. Implements all non-dismissible Red findings (`PLACE_CLOSED`, `SCHEDULE_OVERLAP_OR_TRAVEL_GAP`, `HARD_BOOKING_ENCROACHMENT`, `DAY_BOUNDARY_OVERFLOW`) and dismissible/toggleable Yellow findings (`PEAK_HOURS_OVERLAP`, `LONG_TRAVEL_SEGMENT`, `ROUTE_BACKTRACKING`, `CONTINUOUS_DENSE_SCHEDULE`, `MISSING_MEAL_WINDOW`, `SELF_DRIVE_VEHICLE_LEFT_BEHIND`) plus explicit unknown-data diagnostics (`MISSING_OPENING_HOURS`, `MISSING_TRAVEL_ESTIMATE`, `RELATIVE_DAY_UNMATERIALIZED`, `MIXED_TIME_BASIS_UNCOMPARABLE`, `RED_ERROR_NOT_DISMISSIBLE`).
   - [execution_transforms.py](../backend/src/travel_partner/modules/itinerary/domain/execution_transforms.py): pure two-phase `preview_ripple_shift` / `apply_ripple_shift`, `preview_disruption_recovery` / `apply_disruption_recovery`, `preview_transport_switch` / `apply_transport_switch`, returning immutable `(updated_context, preview, proposed_effects)` with complete canonical `preview_input_hash` verification and zero I/O.
3. **Hermes-Safe Pure TypeScript Mirrors (`apps/mobile/src/domain/`):**
   - [time/index.ts](../apps/mobile/src/domain/time/index.ts): added `TimeDomainErrorTs`, `validateIanaTimezoneTs`, `resolveLocalTimeTs` (including `shifted_after_gap_candidate` / `SHIFT_FORWARD` and `NEXT_VALID` + `EARLIER`/`LATER`), and `computeEffectiveTripStateTs` matching Python `compute_effective_trip_state`.
   - [schedule/types.ts](../apps/mobile/src/domain/schedule/types.ts), [schedule/conflicts.ts](../apps/mobile/src/domain/schedule/conflicts.ts), [schedule/transforms.ts](../apps/mobile/src/domain/schedule/transforms.ts), [schedule/index.ts](../apps/mobile/src/domain/schedule/index.ts), re-exported through [domain/index.ts](../apps/mobile/src/domain/index.ts). Reuses existing pure Hermes helpers (`canonicalizeJcs`, `computeJcsSha256`, `createMoneyTs`, `convertMoneyTs`, `createFxSnapshotTs`, `probeLocalTimeTs`) with zero `node:*`, `Buffer`, React/UI, network, or storage dependencies.
4. **Shared Conformance Fixture:** [execution-v1.json](../contracts/conformance/execution-v1.json) (`execution-conformance/v1`, `609,606` bytes, **100 vectors across 9 sections**).

---

## 3. Acceptance Checklist Evidence Mapping (`B1-SCOPE-01` .. `B1-HAND-01`)

| Checklist ID | Implementation Artifacts & Production Functions | Verification Tests & Evidence |
| --- | --- | --- |
| `B1-SCOPE-01` | [r1-2-b1-domain-contract.md](r1-2-b1-domain-contract.md), pure Python modules under `backend/src/travel_partner/modules/itinerary/domain/`, pure TS mirrors under `apps/mobile/src/domain/{schedule,time}/`, [execution-v1.json](../contracts/conformance/execution-v1.json) | Starting HEAD `05c6435`, ordered commits `817d6bb`, `2bd7681`, `b26a31c`; `git status --short` preserves all B0 acceptance/UX/`.vscode/` files unstaged; zero DB/API/sync/worker/UI files modified. |
| `B1-DOM-01` | `execution_types.py` (`ExecutionScheduleContext`, `ExecutionScheduleItem`, `SourceRevisions`, `TripWarningSettings`, `GeoPoint`, `adapt_trip_plan_snapshot`, `execution_context_from_dict`); TS `schedule/types.ts` (`validateExecutionContextTs`, `serializeContextCanonicalTs`) | `test_stage_a_r1_1_plan_adapter_and_effective_state_oracle`, `test_stage_c_shared_conformance_execution_v1_complete_parity` (`jcs_hash_vectors`, `validation_and_bounds_vectors`), TS Jest `r1_2_b1.execution.conformance.test.ts`. |
| `B1-CON-01` | `execution_conflicts.py` (`evaluate_schedule_conflicts`, `resolve_execution_item`, `make_conflict_finding`); TS `schedule/conflicts.ts` (`evaluateScheduleConflictsTs`) | `test_stage_a_closed_hours_override_endpoint_equality_and_cross_midnight`; `execution-v1.json` `conflict_evaluation_vectors` (`red_place_closed_holiday_non_dismissible`, `trip_opening_override_and_exact_endpoint_equality`, `split_window_gap_breach_and_cross_midnight_containment`, `red_hard_booking_buffer_encroachment_5m`, `hard_booking_buffer_exact_deadline_equality_valid`). |
| `B1-CON-02` | `execution_conflicts.py` (`evaluate_schedule_conflicts` Yellow checks + fingerprint/input-hash dismissal matching); TS `schedule/conflicts.ts` (`evaluateScheduleConflictsTs`) | `test_stage_a_yellow_thresholds_dismissals_material_change_tour_and_free_rest`; `execution-v1.json` (`yellow_ac04_2_long_travel_75m_default_60m`, `yellow_ac04_2_long_travel_75m_raised_90m_clean`, `yellow_min_threshold_15m_exact_vs_disabled`, `yellow_max_thresholds_300m_12h_exact_boundary_clean`, `yellow_per_category_disable_suppresses_long_travel`, `yellow_individual_dismissal_matches_unchanged_inputs`, `yellow_dismissed_then_resurfaced_on_material_input_change`, `yellow_peak_density_meal_included_tour_and_free_rest`, `yellow_pure_geometry_backtracking_and_self_drive_ec04_6`). |
| `B1-RIP-01` | `execution_transforms.py` (`preview_ripple_shift`, `apply_ripple_shift`, `RippleShiftRequest`, `RippleShiftDecisions`); TS `schedule/transforms.ts` (`previewRippleShiftTs`, `applyRippleShiftTs`) | `test_stage_b_ripple_ac06_1_keep_needs_review_dst_and_bounds`; `execution-v1.json` `ripple_shift_vectors` (`ac06_1_preview_30m_encroachment_blocked`, `ac06_1_shorten_walk_resolves_cleanly`, `ac06_1_skip_walk_to_backup_effect`, `ac06_1_keep_needs_review_retains_red_finding`, `protected_pinned_fixed_instant_done_and_other_leg_unchanged`, `ripple_day_boundary_overflow_blocks_apply`, `ripple_preview_rejects_protected_hard_booking_decision`). |
| `B1-DIS-01` | `execution_transforms.py` (`preview_disruption_recovery`, `apply_disruption_recovery`, `_resolve_backup_anchor`, `_rank_backup_candidates`); TS `schedule/transforms.ts` (`previewDisruptionRecoveryTs`, `applyDisruptionRecoveryTs`) | `test_stage_b_disruption_and_transport_switch_ac06_2`; `execution-v1.json` `disruption_recovery_vectors` (`disruption_place_closed_day_trip_swap_current_location_ec06_3`, `disruption_bad_weather_fallback_last_completed_ec06_5`, `disruption_cancellation_defer_to_day`, `disruption_delay_shorten_must_go_priority`, `disruption_unavailable_anchor_no_fabricated_coords`). |
| `B1-TRN-01` | `execution_transforms.py` (`preview_transport_switch`, `apply_transport_switch`); TS `schedule/transforms.ts` (`previewTransportSwitchTs`, `applyTransportSwitchTs`) | `test_stage_b_disruption_and_transport_switch_ac06_2`; `execution-v1.json` `transport_switch_vectors` (`ac06_2_taxi_to_bus_exact_deltas_and_10m_lateness`, `ac06_2_protected_target_rejects_combined_ripple`, `ec06_4_inter_leg_booked_transit_blocked_then_confirmed`, `ec06_4_inter_leg_booked_transit_confirmed_detach_intent`, `transport_combined_switch_plus_ripple_on_flexible_item`, `transport_unknown_duration_and_unknown_cost_never_zero`, `transport_cross_currency_fx_conversion_usd_to_vnd`, `transport_missing_fx_snapshot_rejected`, `transport_self_drive_switch_advisory_ec04_6`). |
| `B1-PRE-01` | `execution_transforms.py` (`_validate_preview_envelope`, canonical envelope hashing in `_compute_ripple_state` / `_compute_disruption_state` / `_compute_transport_switch_state`); TS `schedule/transforms.ts` (`validatePreviewEnvelopeTs`) | `execution-v1.json` `ripple_shift_vectors` (`ripple_noop_zero_delta`, `ripple_apply_rejects_stale_source_revision`, `ripple_apply_rejects_settings_drift_hash_mismatch`, `ripple_apply_rejects_travel_estimate_drift_hash_mismatch`, `ripple_apply_rejects_tampered_hash`) + input deep-immutability assertions on every Python & TS conformance vector and 600 property scenarios. |
| `B1-TIME-01` | Reused `temporal.py` (`probe_local_time`, `resolve_local_time`, `TzProvider`) + `execution_conflicts.py` UTC ordering; TS `time/index.ts` (`probeLocalTimeTs`, `resolveLocalTimeTs`) | `execution-v1.json` `dst_resolution_vectors` (6 vectors), `ripple_dst_gap_*` (3), `ripple_dst_fold_*` (3), `dateline_utc_chronological_overlap_not_lexicographic`, `relative_day_only_unmaterialized_diagnostic`, `mixed_fixed_local_and_relative_day_uncomparable_diagnostic`, `invalid_relative_day_with_fabricated_utc`; device-zone invariance asserted on every conflict vector across `Pacific/Kiritimati` and `Pacific/Pago_Pago`. |
| `B1-STATE-01` | Reused Python oracle `temporal.py` (`compute_effective_trip_state`); TS mirror `time/index.ts` (`computeEffectiveTripStateTs`) | `execution-v1.json` `effective_trip_state_vectors` (9 vectors: start/end exact equality, `ACTIVE`/`COMPLETED` non-regression, `Pacific/Pago_Pago` & `Pacific/Kiritimati` invariance, `NON_UTC_NOW`, `INVALID_IANA_TIMEZONE`) evaluated identically in Python & TS. |
| `B1-BOUND-01` | `execution_types.py` (`validate_execution_context`, `MAX_SCHEDULE_ITEMS_PER_TRIP = 1000`); TS `schedule/types.ts` (`validateExecutionContextTs`, `MAX_SCHEDULE_ITEMS_PER_TRIP = 1000`) | `execution-v1.json` `validation_and_bounds_vectors` (13 vectors covering `0`, `1`, malformed enums, thresholds `14`/`301`/`1`/`13`, `0` duration, lat `91.0`, duplicate ID, unknown leg, revision `0`) + programmatic `0 / 1 / 1,000 / 1,001` (`SCHEDULE_ITEM_LIMIT_EXCEEDED`) tests in both `test_r1_2_b1_execution_domain.py` and `r1_2_b1.execution.conformance.test.ts`. |
| `B1-PAR-01` | [execution-v1.json](../contracts/conformance/execution-v1.json) (`execution-conformance/v1`, 9 sections / 100 vectors) | Both `test_stage_c_shared_conformance_execution_v1_complete_parity` (Python) and `R1.2-B1 Stage C — Shared execution-v1.json full cross-language parity` (TS Jest) independently load the entire file, fail on missing/unknown/skipped sections or cases, and assert exact deep equality on all 100 vectors (including all RFC 8785 JCS SHA-256 preview hashes and 20 seeded cross-language parity cases). |
| `B1-PROP-01` | [test_r1_2_b1_execution_properties.py](../backend/tests/unit/test_r1_2_b1_execution_properties.py) (`PROPERTY_SEED = 20261211`, 600 scenarios) | Section 5 below reports exact seed (`20261211`), counts (`300` Ripple + `300` Disruption = `600` nontrivial scenarios), and nonzero coverage distribution across all fixities, `FIXED_INSTANT`, `DONE`, unrelated scope, all 4 triggers, accepted paths, and all rejection/stale paths. |
| `B1-ARCH-01` | [test_layer_boundaries.py](../backend/tests/architecture/test_layer_boundaries.py) (`test_r1_2_b1_execution_domain_purity_and_acyclicity`); [r1_2_b1.execution.conformance.test.ts](../apps/mobile/tests/r1_2_b1.execution.conformance.test.ts) (`ts.createSourceFile` AST & DFS acyclicity suite) | Python AST verifies zero framework/I/O/network/random/ambient-clock imports and acyclic `modules.*.domain.*` reuse. TypeScript Compiler API AST verifies zero React/UI/persistence/network/Node imports, zero `Buffer`/`process`/`fetch`/`Date.now`/`new Date()`/`Math.random`, and zero cycles across `src/domain/**`. |
| `B1-REG-01` | Full backend & mobile verification commands + real Hermes (`babel-preset-expo` + `hermesc -emit-binary`) & Node-global-stripped `node:vm` proof | Section 6 reports exact commands, cwd, counts (`351` fast backend, `19/19` Jest suites / `173` tests, `4,683,552`-byte Android Hermes bundle, pure-domain `hermesc` + Node-free VM proof). |
| `B1-REG-02` | Unchanged OpenAPI/generated types/manifest (`20261209_0008`), preserved R1.1 temporal/route/money/worker/font-layout suites | `export_openapi.py --check` PASS, `generate-api-types.mjs --check` PASS, `schema_manifest.json` remains `20261209_0008`, all 19 mobile Jest suites (including `r1.fontlayout.200.test.tsx` and `r1_1.fontlayout.200.test.tsx`) PASS; fresh vs reused DB/container/native boundary documented in Section 7. |
| `B1-HAND-01` | [r1-2-b1-domain-contract.md](r1-2-b1-domain-contract.md), [r1-2-b1-evidence.md](r1-2-b1-evidence.md) | Every checklist row mapped; exact commit & remote CI provenance recorded; `check_repo_hygiene.py`, `test_operational_handoff.py`, and `git diff --check` pass; pre-existing local docs/UX/`.vscode/` untouched; ready for review without self-acceptance or B2 start. |

---

## 4. Conformance Fixture Categories & Provenance ([execution-v1.json](../contracts/conformance/execution-v1.json))

- **Fixture Version / Rule Set:** `execution-conformance/v1` / `execution-rules/v1` (`609,606` bytes, **100 total vectors**).
- **Expected-Value Provenance:** All domain expectations (states, UTC instants, conflict codes, severities, encroachment minutes, signed duration/cost minor-unit deltas, shifted wall times, protected item IDs, blocking codes, backup anchor sources, proposed effects, and canonical error codes) were explicitly authored from the specification clauses (`BR-04.1/3/7/9/10/13`, `BR-06.4/5/8`, `EC-04.4/6`, `EC-06.3/4/5`, `AC-04.2/23`, `AC-06.1/2/5`, `ADR-005`) and independently verified by both Python (`pytest`) and TypeScript (`Jest`) implementations with exact RFC 8785 JCS SHA-256 hash parity (plus 2 standalone hand-canonicalized `jcs_hash_vectors` checked directly against `hashlib.sha256` and pure-TS `sha256HexPure`).

| Section in `execution-v1.json` | Vector Count | Coverage Summary |
| --- | ---: | --- |
| `jcs_hash_vectors` | 2 | Hand-written canonical JCS strings & SHA-256 digests (currency/geo strings + Unicode Vietnamese/Japanese text) |
| `effective_trip_state_vectors` | 9 | Start/end UTC boundary equality, `ACTIVE`/`COMPLETED` non-regression, `Pacific/Pago_Pago` & `Pacific/Kiritimati` invariance, `NON_UTC_NOW`, `INVALID_IANA_TIMEZONE` |
| `dst_resolution_vectors` | 6 | `America/New_York` 2026 spring-forward gap (`REJECT`, `NEXT_VALID`, `SHIFT_FORWARD`) and fall-back fold (`REJECT`, `EARLIER`, `LATER`) |
| `conflict_evaluation_vectors` | 18 | Closed holiday & non-dismissible Red, trip-only override + endpoint equality, split/cross-midnight windows, HardBooking buffer encroachment vs exact deadline equality, `AC-04.2` (`75m` vs `60m`/`90m`), min/max endpoints (`15m`, `300m`, `12h`), category disable, dismissal & material-change re-evaluation, peak/density/meal-included tour/unlinked `FREE_REST`, pure-geometry backtracking, `EC-04.6` self-drive, explicit unknowns, date-line UTC ordering, `RELATIVE_DAY` & mixed-basis diagnostics |
| `ripple_shift_vectors` | 18 | `AC-06.1` (`+60m` -> `30m` encroachment, blocked apply, `SHORTEN`, `SKIP_TO_BACKUP`, `KEEP_NEEDS_REVIEW` retaining Red), zero-delta no-op, stale revision, settings drift, travel-estimate drift, tampered hash, protected HardBooking decision rejection, `PINNED`/`FIXED_INSTANT`/`DONE`/past/other-leg preservation, DST gap/fold choices (6), day-boundary overflow |
| `disruption_recovery_vectors` | 5 | All 4 triggers (`PLACE_CLOSED`, `BAD_WEATHER`, `CANCELLATION`, `DELAY`), Day-Trip `CURRENT_LOCATION` (`EC-06.3`), fallback `LAST_COMPLETED_ITEM` (`EC-06.5`), `NEXT_SCHEDULED_ITEM`, `UNAVAILABLE` anchor diagnostic, Must-go priority, `SHORTEN`/`DEFER_TO_DAY`/`SWAP_WITH_BACKUP` |
| `transport_switch_vectors` | 9 | `AC-06.2` (`+25m`, `-130000`, `-330000`, `10m` HardBooking lateness), protected-target combined-ripple rejection, `EC-06.4` inter-leg HardBooking detach blocked & confirmed (`external_vendor_cancelled=false`), flexible combined switch+ripple, unknown duration/cost never `0`, cross-currency `USD->VND` FX snapshot & missing-FX `CURRENCY_MISMATCH`, `EC-04.6` self-drive advisory |
| `validation_and_bounds_vectors` | 13 | `0` items valid, `1` item valid, invalid fixity enum, out-of-range thresholds (`14`/`301`/`1`/`13`), fabricated UTC on `RELATIVE_DAY`, `0` duration, out-of-range coords (`91.0`), duplicate item ID, unknown leg cross-scope ref, revision `0` |
| `seeded_cross_language_parity_vectors` | 20 | Deterministic seeded (`20261211`) multi-leg Ripple (10) & Disruption (10) schedules verified bit-for-bit identically in Python and TypeScript |
| **Total** | **100** | Evaluated in full (`100 / 100`, `0` skipped) by both Python and TypeScript suites |

---

## 5. Seeded Randomized Property Suite (`B1-PROP-01`)

- **Test:** `backend/tests/unit/test_r1_2_b1_execution_properties.py::test_r1_2_b1_600_seeded_randomized_ripple_and_disruption_invariants`
- **Deterministic Seed:** `20261211` (stdlib `random.Random`, zero external dependencies)
- **Scenarios Executed:** **600 nontrivial randomized multi-leg schedules** (`300` Ripple Shift + `300` Disruption Recovery; zero empty/no-op counted).
- **Invariants Asserted Across All 600 Scenarios:** Full protected records (`PINNED`, `HARD_BOOKING`, `FIXED_INSTANT`, `DONE`) and IDs unchanged; unrelated-day and unrelated-leg items unchanged; bookings list unchanged; input context deep-immutable across preview, successful apply, and failed apply; repeat determinism and `Pacific/Pago_Pago` / `Pacific/Kiritimati` device-timezone invariance; Red conflicts visibly retained after every `KEEP_NEEDS_REVIEW` apply.

| Dimension / Metric | Observed Count |
| --- | ---: |
| `op:RIPPLE_SHIFT` / `op:DISRUPTION_RECOVERY` | `300` / `300` (`600` total) |
| Item fixities: `FLEXIBLE` / `PINNED` / `HARD_BOOKING` | `2,459` / `704` / `711` |
| Item time bases: `FIXED_LOCAL` / `FIXED_INSTANT` | `3,574` / `300` |
| Historical `DONE` items / unrelated-scope items preserved | `200` / `1,200` |
| Disruption triggers: `DELAY` / `CANCELLATION` / `PLACE_CLOSED` / `BAD_WEATHER` | `75` / `75` / `75` / `75` |
| Rejected paths: `DECISION_REQUIRED` (Ripple) / `DISRUPTION_DECISION_REQUIRED` | `278` / `238` |
| Rejected paths: `STALE_PREVIEW_REVISION` / `PROTECTED_ITEM_MUTATION_FORBIDDEN` / `PREVIEW_HASH_MISMATCH` | `32` / `30` / `24` |
| Applied paths (Ripple): `DIRECT_SHIFT` / `KEEP_NEEDS_REVIEW` / `SKIP_TO_BACKUP` | `22` / `139` / `139` |
| Applied paths (Disruption): `MITIGATED` / `SWAP_WITH_BACKUP` / `DEFER_TO_DAY` / `SHORTEN` | `233` / `23` / `22` / `17` |

---

## 6. Local Verification Commands, Environments & Actual Results (`B1-REG-01`, `B1-REG-02`)

**Local Environment:** Windows 11 (`win32`, `2026-12-11`, `+07:00`), Python `3.14.3` (`.venv`), `pytest 9.2.0`, `ruff`, `mypy`, Node.js, TypeScript `5.7.3`, Jest (`jest-expo 52.0.6`), Expo `52.0.49`, React Native `0.76.9` (`hermesc.exe`).

| Scope / CWD | Exact Command | Actual Outcome |
| --- | --- | --- |
| Backend (`D:\Project\TravelPartner\backend`) | `.\.venv\Scripts\ruff.exe check .` | **PASS** — `All checks passed!` |
| Backend (`D:\Project\TravelPartner\backend`) | `.\.venv\Scripts\ruff.exe format --check .` | **PASS** — `241 files already formatted` |
| Backend (`D:\Project\TravelPartner\backend`) | `.\.venv\Scripts\mypy.exe --platform linux src tests scripts` | **PASS** — `Success: no issues found in 232 source files` *(static typecheck targeting Linux; not native Linux runtime execution)* |
| Backend (`D:\Project\TravelPartner\backend`) | `.\.venv\Scripts\mypy.exe --platform win32 src tests scripts` | **PASS** — `Success: no issues found in 232 source files` |
| Backend (`D:\Project\TravelPartner\backend`) | `.\.venv\Scripts\pytest.exe tests -m "not integration" -q` | **PASS** — **`351 passed, 58 deselected, 1 warning in 55.43s`** (includes all 6 execution domain tests / 100 conformance vectors, 600-scenario property test, and 8 architecture boundary tests) |
| Backend (`D:\Project\TravelPartner\backend`) | `.\.venv\Scripts\python.exe scripts/export_openapi.py --check` | **PASS** — `OpenAPI contract is up to date: D:\Project\TravelPartner\contracts\openapi.json` |
| Backend (`D:\Project\TravelPartner\backend`) | `Get-Content src\travel_partner\platform\schema_manifest.json` | **PASS** — `compatible_revisions: ["20261209_0008"]`, `minimum_revision: "20261209_0008"` |
| Mobile (`D:\Project\TravelPartner\apps\mobile`) | `node node_modules/typescript/bin/tsc --noEmit` | **PASS** — `0` errors |
| Mobile (`D:\Project\TravelPartner\apps\mobile`) | `node node_modules/jest/bin/jest.js --watchAll=false --runInBand` | **PASS** — **`19 passed, 19 total` test suites; `173 passed, 173 total` tests in `71.33 s`** (includes all 100 shared conformance vectors, ASR-14 bounds, TS Compiler API AST/cycle check, Expo `babel-preset-expo` + `hermesc -emit-binary` + Node-global-free `node:vm` execution proof, `r1.fontlayout.200.test.tsx`, `r1_1.fontlayout.200.test.tsx`, `r1_1.domain.conformance.test.ts`, `spike_money_01/moneyConformance.test.ts`) |
| Mobile (`D:\Project\TravelPartner\apps\mobile`) | `node scripts/generate-api-types.mjs --check` | **PASS** — `Generated TypeScript OpenAPI types are up to date: D:\Project\TravelPartner\contracts\generated\openapi.d.ts` |
| Mobile (`D:\Project\TravelPartner\apps\mobile`) | `node scripts/check-android-bundle.mjs` | **PASS** — `Android JS bundle export succeeded (_expo/static/js/android/entry-8b516bb9863bcc06ad97524e671f4d7c.hbc, 4683552 bytes)` (`1,266` modules) |
| Repo Root (`D:\Project\TravelPartner`) | `.\backend\.venv\Scripts\python.exe backend/scripts/check_repo_hygiene.py` | **PASS** — `Repository hygiene guard passed.` |
| Repo Root (`D:\Project\TravelPartner`) | `git diff --check` | **PASS** — exit `0`, zero whitespace/conflict issues |

### Hermes Runtime Compatibility Proof Beyond Regex
Because B1 introduces no mobile UI imports of `@/domain/schedule` (deferred to B5), `check-android-bundle.mjs` validates the existing app entry bundle while `r1_2_b1.execution.conformance.test.ts` additionally compiles the **entire 10-file pure domain transitive closure** (`src/platform/security/primitives.ts`, `src/platform/sync/cursor.ts`, `src/domain/{money,time,route,schedule,index}`) through Expo's real `babel-preset-expo` (`engine: "hermes"`), compiles the resulting standalone bundle to real Hermes bytecode via `hermesc -emit-binary` (`win64-bin/hermesc.exe` locally on Windows; `linux64-bin/hermesc` on Ubuntu Linux CI), and executes `computeEffectiveTripStateTs`, `AC-06.1` Ripple Shift, and `AC-06.2` Transport Switch inside a strict `node:vm` sandbox stripped of all Node globals (`Buffer`, `process`, `require`, `global`, `crypto`, `TextEncoder`, `fetch`).

---

## 7. Remote Native-Linux GitHub Actions CI Provenance & Fresh vs Reused Boundary

### Remote GitHub Actions CI (`b26a31cb412e5f15e42a6efe62b1512728b1f6d5` — Native `ubuntu-latest` Linux)
| Workflow | Run ID & Link | Job(s) | Status / Conclusion |
| --- | --- | --- | --- |
| `Repository Hygiene Guard` | [`48739882237`](https://github.com/trquoctoann/TravelPartner/actions/runs/48739882237) | `149829231236` (`forbid-local-paths`) | **completed / success** |
| `Mobile Foundation CI` | [`48739882279`](https://github.com/trquoctoann/TravelPartner/actions/runs/48739882279) | `149829231258` (`mobile-checks`, native Linux `tsc` + 19-suite Jest incl. `linux64-bin/hermesc` + Android Hermes bundle) | **completed / success** |
| `Backend CI Harness` | [`48739882405`](https://github.com/trquoctoann/TravelPartner/actions/runs/48739882405) | `149829231546` (`backend-container-and-security`), `149829231880` (`backend-checks`), `149829231938` (`backend-db-integration`) | **completed / success** (all 3 jobs green) |

### Fresh vs Reused Verification & Local Service State
- **Freshly Executed:** All pure-domain unit, 100-vector cross-language conformance, 600-scenario property, Python/TypeScript AST/cycle boundary, Hermes `hermesc` + Node-free VM runtime, full fast backend (`351` tests), full mobile Jest (`19` suites / `173` tests), OpenAPI/API-type drift, Android Hermes bundle, and repository hygiene checks were executed fresh locally AND on remote native-Linux GitHub Actions CI at `b26a31c`.
- **Reused Locally (Justified by Zero Diff):** Local PostgreSQL (`travel-partner-postgres` remained `Exited (0)`) and Redis (`redis` remained `Exited (0)`) were not started or modified because B1 touched zero migrations, ORM models, repositories, SQL/RLS policies, worker processes, or API/Sync wire paths. Local PostgreSQL integration checks (`58` deselected locally) are reused from locally accepted `R1.2-B0` (`05c6435`), and remote Linux PostgreSQL integration (`backend-db-integration` in run `48739882405`) provides fresh CI regression proof.
- **Unchanged Platform Deferrals / Out-of-Scope Gates:** Physical Android/iOS device runtime checks, ADB builds, cloud deployment, and B2–B6 runtime feature wiring remain outside B1 scope.

---

## 8. Remaining Gates
1. Independent Architect/Reviewer review and acceptance decision for `R1.2-B1` (`05c6435..HEAD`).
2. `R1.2-B2` (transactional server execution APIs, authoritative revalidation, persistence/audit orchestration, and Migration `0009` if authorized) remains unstarted pending B1 acceptance and explicit assignment.
