# `R1.2-B1` Execution Domain & Conformance Evidence

- **Prepared:** `2026-12-11` (`Asia/Bangkok`, `+07:00`); **Updated after independent review (`F1`–`F3`):** `2026-12-14` (`Asia/Bangkok`, `+07:00`)
- **Batch Scope:** `R1.2-B1` — Pure Python execution/conflict/Ripple Shift/Disruption Recovery/Live Transport Switch domain, Hermes-safe TypeScript mirrors, effective trip-state parity, shared `execution-v1.json` conformance fixtures, seeded property tests, and architecture/Hermes runtime boundary proofs.
- **Review Status:** **READY FOR INDEPENDENT RE-REVIEW** (`F1`–`F3` P2 review findings fixed and regression-tested across Python and TypeScript; not self-accepted; acceptance authority remains with the independent Architect/Reviewer against [r1-2-b1-acceptance-checklist.md](r1-2-b1-acceptance-checklist.md)).

---

## 1. Baseline, Ordered Commits, and Preserved Local State (`B1-SCOPE-01`)

- **Verified Entry HEAD:** `05c6435ae074e9264faecb04546e5e4ea59f5b19` (`R1.2-B0` independently accepted locally per [r1-2-b0-review-2026-12-11.md](r1-2-b0-review-2026-12-11.md); both B0 P2 findings closed).
- **Ordered `R1.2-B1` Commits (B1-owned paths only, explicit staging):**
  1. `817d6bb9fccc67ecd6fc7e5bdcbe1b95801e85ba` (`2026-12-11 14:22:54 +0700`) — `feat(execution-domain): add R1.2-B1 contract, conflict engine, and effective state mirrors`
  2. `2bd76812af4a87d255288d7d3bd77099cb7c922d` (`2026-12-11 14:33:33 +0700`) — `feat(execution-domain): add Ripple Shift, Disruption, and Transport Switch mirrors`
  3. `b26a31cb412e5f15e42a6efe62b1512728b1f6d5` (`2026-12-11 14:52:08 +0700`) — `test(execution-domain): add execution-v1 conformance fixtures, property, and boundary suites`
  4. `f0f1bd490c4fd6124a629a5e7e0f1c15a1915f6a` (`2026-12-11 14:56:22 +0700`) — `docs(engineering): add R1.2-B1 execution evidence for review`
  - *(Intervening Architect documentation/UX baseline commit: `f52627706f54406208e786af8f55a4895694c87e` — preserved untouched.)*
  5. `0f97028c309e89d856e15f6eae6ef53e0543109b` (`2026-12-14 08:34:42 +0700`) — `fix(execution-domain): close R1.2-B1 review findings F1-F3 with regressions`
  6. `4a7d47a8738c55b22b97a6e8991cc200ab4a1e0a` (`2026-12-14 08:42:37 +0700`) — `test(mobile): speed up and bound Hermes pure-domain bundle test timeout`
  7. Updated evidence commit — `docs(engineering): update R1.2-B1 evidence after F1-F3 fixes` (tracks only `engineering/r1-2-b1-evidence.md`).
- **Pre-existing Local Work Preserved Untouched and Unstaged:**
  - Owner/Architect UX working edits (`engineering/ux/README.md` and untracked `engineering/ux/dux-03-*`, `engineering/ux/prototypes/*`) and `.vscode/`.
  - Gitignored local directories: `docs/`, `.local/` (verified zero tracked paths via `check_repo_hygiene.py`).
- **Scope Exclusions Observed (`0` out-of-scope changes):**
  - No Migration `0009`, ORM/repositories, SQL/RLS changes, FastAPI endpoints/auth wiring, Sync `v3` or `v1`/`v2` changes, SQLCipher/SyncCoordinator/clock-anchor persistence, native boot bridge, worker handlers or enabled recurring schedules, source-mutation outbox hooks, mobile UI/components/tokens/assets/navigation, `DUX-02`/`DUX-03` edits, SDK/dependency upgrades, cloud/ADB/device operations, or Money/Vault prototype retirement.

---

## 2. Independent Review Findings (`F1`–`F3`) Closure Summary

All three confirmed P2 findings from the `2026-12-11` independent review of `05c6435..f0f1bd4` were fixed identically in Python and TypeScript, verified against the independent counterexamples in both runtimes, and promoted into 11 permanent regression vectors in [execution-v1.json](../contracts/conformance/execution-v1.json) (`100 -> 111` total vectors):

| Finding | Root Cause Fixed | Python & TypeScript Fixes | Permanent Regression Vectors & Assertions |
| --- | --- | --- | --- |
| **F1 (P2)** Whole-visit containment across DST transitions | Comparing only local start/end minutes misclassified visits spanning a DST fall-back fold (e.g., `America/New_York` `2026-11-01 01:45 EARLIER` for `30m` -> `05:45Z..06:15Z`, ending `01:15 EST`) as contained inside `01:30–01:50` because `90 <= 105 && 75 <= 110`. | Added exact constant-offset half-open UTC sub-interval decomposition (`_decompose_visit_local_second_segments` in [execution_conflicts.py](../backend/src/travel_partner/modules/itinerary/domain/execution_conflicts.py); `decomposeVisitLocalSecondSegmentsTs` in [conflicts.ts](../apps/mobile/src/domain/schedule/conflicts.ts)) splitting at every exact UTC offset transition via 1-second binary search; applied to shared opening windows, trip-local overrides, overnight tails, and `PEAK_HOURS_OVERLAP`. | 5 new conflict vectors: `dst_fold_visit_crosses_closing_time_place_closed` (exact `05:45:00Z..06:15:00Z` -> `PLACE_CLOSED`), `dst_fold_visit_trip_override_crosses_closing_place_closed`, `dst_fold_visit_contained_in_overnight_tail_with_5m_peak_overlap` (valid overnight open + `5m` peak overlap), `dst_spring_forward_visit_ending_at_gap_boundary_exact_open`, `dst_spring_forward_visit_crossing_gap_past_closing_place_closed`. |
| **F2 (P2)** Silent clamping of unrepresentable `RELATIVE_DAY` shift | `_shift_relative_day_item` / `shiftRelativeDayItemTs` clamped starts outside `[00:00:00, 23:59:59]` to `23:59:00` or `00:00:00`, turning `+60m` at `23:30` into `+29m` under `KEEP_NEEDS_REVIEW`, and discarded input seconds. | Updated `_shift_relative_day_item` ([execution_transforms.py](../backend/src/travel_partner/modules/itinerary/domain/execution_transforms.py)) and `shiftRelativeDayItemTs` ([transforms.ts](../apps/mobile/src/domain/schedule/transforms.ts)) to compute exact local seconds (preserving seconds), never clamp out-of-day starts, and fail closed with blocking code/diagnostic `UNREPRESENTABLE_RELATIVE_DAY_START` (`can_apply=False`, `DECISION_REQUIRED`, zero mutation) even under `KEEP_NEEDS_REVIEW` across Ripple Shift, Disruption Recovery, and combined Transport Switch+Ripple until resolved explicitly (`SKIP_TO_BACKUP` / `DEFER_TO_DAY`). Representable starts with end-only midnight overflow retain exact requested time and seconds. | 4 new Ripple vectors + Disruption `DELAY` assertion: `ripple_relative_day_positive_start_overflow_blocks_keep_needs_review`, `ripple_relative_day_negative_start_overflow_blocks_keep_needs_review`, `ripple_relative_day_unrepresentable_start_resolved_by_skip_to_backup`, `ripple_relative_day_representable_start_end_overflow_keep_needs_review_preserves_seconds` (asserting full updated fields: `local_time="23:30:15"`, `day_index=1`, `duration_minutes=60`, `local_date=null`, `start_utc=null`, `end_utc=null`, `NEEDS_REVIEW`, retained Red `DAY_BOUNDARY_OVERFLOW`). |
| **F3 (P2)** Missing Day-Trip scope validation on `disrupted_item_id` | Disruption preview validated only `leg_id` and `day_index` for `disrupted_item_id`, allowing a `dt-nara` item under `scope_day_trip_id="dt-other"` to return `can_apply=true` with empty `impacted_item_ids`. | Moved `_in_scope` / `inScope` above `disrupted_item_id` validation in [execution_transforms.py](../backend/src/travel_partner/modules/itinerary/domain/execution_transforms.py) and [transforms.ts](../apps/mobile/src/domain/schedule/transforms.ts) so any `disrupted_item_id` outside the complete `(leg_id, day_index, scope_day_trip_id)` predicate raises `CROSS_SCOPE_REFERENCE` with zero mutation. | 2 new Disruption negative vectors: `disruption_foreign_day_trip_disrupted_item_rejected_cross_scope` (`dt-nara` item under `dt-other` scope) and `disruption_base_leg_item_rejected_under_day_trip_scope_cross_scope` (base-leg item under `dt-nara` scope), asserting `CROSS_SCOPE_REFERENCE` and input immutability in both runtimes. |

---

## 3. Deliverables & Acceptance Checklist Mapping (`B1-SCOPE-01` .. `B1-HAND-01`)

| Checklist ID | Implementation Artifacts & Production Functions | Verification Tests & Evidence |
| --- | --- | --- |
| `B1-SCOPE-01` | [r1-2-b1-domain-contract.md](r1-2-b1-domain-contract.md), pure Python modules under `backend/src/travel_partner/modules/itinerary/domain/`, pure TS mirrors under `apps/mobile/src/domain/{schedule,time}/`, [execution-v1.json](../contracts/conformance/execution-v1.json) | Starting HEAD `05c6435`, ordered B1 commits `817d6bb`, `2bd7681`, `b26a31c`, `f0f1bd4`, `0f97028`, `4a7d47a`; `git status --short` preserves all `engineering/ux/` and `.vscode/` files unstaged; zero DB/API/sync/worker/UI files modified. |
| `B1-DOM-01` | `execution_types.py` (`ExecutionScheduleContext`, `ExecutionScheduleItem`, `SourceRevisions`, `TripWarningSettings`, `GeoPoint`, `adapt_trip_plan_snapshot`, `execution_context_from_dict`); TS `schedule/types.ts` (`validateExecutionContextTs`, `serializeContextCanonicalTs`) | `test_stage_a_r1_1_plan_adapter_and_effective_state_oracle`, `test_stage_c_shared_conformance_execution_v1_complete_parity` (`jcs_hash_vectors`, `validation_and_bounds_vectors`), TS Jest `r1_2_b1.execution.conformance.test.ts`. |
| `B1-CON-01` | `execution_conflicts.py` (`evaluate_schedule_conflicts`, `_decompose_visit_local_second_segments`, `_is_visit_contained_in_windows`, `resolve_execution_item`, `make_conflict_finding`); TS `schedule/conflicts.ts` (`evaluateScheduleConflictsTs`, `decomposeVisitLocalSecondSegmentsTs`, `isVisitContainedInWindowsTs`) | `test_stage_a_closed_hours_override_endpoint_equality_and_cross_midnight`, `test_f1_f2_f3_review_regressions_exact_invariants`; `execution-v1.json` `conflict_evaluation_vectors` (23 vectors incl. DST fold, override across fold, overnight tail across fold, spring-forward gap boundary & crossing, holiday, non-dismissible Red, HardBooking buffers). |
| `B1-CON-02` | `execution_conflicts.py` (`evaluate_schedule_conflicts`, `_peak_overlap_minutes`, dismissal fingerprint/input-hash matching); TS `schedule/conflicts.ts` (`evaluateScheduleConflictsTs`, `peakOverlapMinutesTs`) | `test_stage_a_yellow_thresholds_dismissals_material_change_tour_and_free_rest`, `test_f1_f2_f3_review_regressions_exact_invariants`; `execution-v1.json` (`AC-04.2` `75m` vs `60m`/`90m`, `15m`/`300m`/`12h` endpoints, per-category disable, dismissal & material-change re-evaluation, peak across fold `5m`, density, meal-included tour, unlinked `FREE_REST`, pure-geometry backtracking, `EC-04.6`). |
| `B1-RIP-01` | `execution_transforms.py` (`preview_ripple_shift`, `apply_ripple_shift`, `_shift_relative_day_item`); TS `schedule/transforms.ts` (`previewRippleShiftTs`, `applyRippleShiftTs`, `shiftRelativeDayItemTs`) | `test_stage_b_ripple_ac06_1_keep_needs_review_dst_and_bounds`, `test_f1_f2_f3_review_regressions_exact_invariants`; `execution-v1.json` `ripple_shift_vectors` (22 vectors incl. `AC-06.1`, `SHORTEN`/`SKIP_TO_BACKUP`/`KEEP_NEEDS_REVIEW`, protected immutability, DST gap/fold, positive/negative `RELATIVE_DAY` overflow fail-closed, representable end-only overflow preserving seconds). |
| `B1-DIS-01` | `execution_transforms.py` (`preview_disruption_recovery`, `apply_disruption_recovery`, `_resolve_backup_anchor`, `_rank_backup_candidates`); TS `schedule/transforms.ts` (`previewDisruptionRecoveryTs`, `applyDisruptionRecoveryTs`) | `test_stage_b_disruption_and_transport_switch_ac06_2`, `test_f1_f2_f3_review_regressions_exact_invariants`; `execution-v1.json` `disruption_recovery_vectors` (7 vectors incl. all 4 triggers, `EC-06.3`/`EC-06.5` anchors, `UNAVAILABLE`, Must-go priority, and F3 foreign/base-leg Day-Trip `CROSS_SCOPE_REFERENCE` rejections). |
| `B1-TRN-01` | `execution_transforms.py` (`preview_transport_switch`, `apply_transport_switch`); TS `schedule/transforms.ts` (`previewTransportSwitchTs`, `applyTransportSwitchTs`) | `test_stage_b_disruption_and_transport_switch_ac06_2`; `execution-v1.json` `transport_switch_vectors` (9 vectors incl. `AC-06.2` `+25m`/`-130000`/`-330000`/`10m` lateness, protected combined-ripple rejection, `EC-06.4` detach blocked & confirmed, unknown duration/cost, FX conversion & `CURRENCY_MISMATCH`, `EC-04.6`, propagated `UNREPRESENTABLE_RELATIVE_DAY_START`). |
| `B1-PRE-01` | `execution_transforms.py` (`_validate_preview_envelope`, canonical envelope hashing); TS `schedule/transforms.ts` (`validatePreviewEnvelopeTs`) | `execution-v1.json` stale revision, settings drift, travel-estimate drift, tampered hash, and no-op vectors + input deep-immutability assertions on all 111 conformance vectors and 600 property scenarios. |
| `B1-TIME-01` | Reused `temporal.py` (`probe_local_time`, `resolve_local_time`, `TzProvider`) + exact UTC sub-interval DST traversal in `execution_conflicts.py`; TS `time/index.ts` (`probeLocalTimeTs`, `resolveLocalTimeTs`, `offsetSecondsAtUtcTs`) | `execution-v1.json` `dst_resolution_vectors` (6), `ripple_dst_gap_*` (3), `ripple_dst_fold_*` (3), F1 fold & spring-forward conflict vectors (5), date-line UTC ordering, `RELATIVE_DAY` & mixed-basis diagnostics, device-zone invariance across `Pacific/Kiritimati` and `Pacific/Pago_Pago`. |
| `B1-STATE-01` | Reused Python oracle `temporal.py` (`compute_effective_trip_state`); TS mirror `time/index.ts` (`computeEffectiveTripStateTs`) | `execution-v1.json` `effective_trip_state_vectors` (9 vectors: start/end equality, `ACTIVE`/`COMPLETED` non-regression, Pacific extremes invariance, `NON_UTC_NOW`, `INVALID_IANA_TIMEZONE`). |
| `B1-BOUND-01` | `execution_types.py` (`validate_execution_context`, `MAX_SCHEDULE_ITEMS_PER_TRIP = 1000`); TS `schedule/types.ts` (`validateExecutionContextTs`, `MAX_SCHEDULE_ITEMS_PER_TRIP = 1000`) | `execution-v1.json` `validation_and_bounds_vectors` (13 vectors) + programmatic `0 / 1 / 1,000 / 1,001` (`SCHEDULE_ITEM_LIMIT_EXCEEDED`) tests in both Python and TS suites. |
| `B1-PAR-01` | [execution-v1.json](../contracts/conformance/execution-v1.json) (`execution-conformance/v1`, 9 sections / **111 vectors**) | Both `test_stage_c_shared_conformance_execution_v1_complete_parity` (Python) and `R1.2-B1 Stage C — Shared execution-v1.json full cross-language parity` (TS Jest) independently load the entire file, fail on missing/unknown/skipped sections or cases, and assert exact deep equality on all 111 vectors. |
| `B1-PROP-01` | [test_r1_2_b1_execution_properties.py](../backend/tests/unit/test_r1_2_b1_execution_properties.py) (`PROPERTY_SEED = 20261211`, 600 scenarios) | Section 5 reports exact seed (`20261211`), counts (`300` Ripple + `300` Disruption = `600` nontrivial scenarios), and nonzero coverage distribution across all fixities, `FIXED_INSTANT`, `DONE`, unrelated scope, all 4 triggers, accepted paths, and all rejection/stale paths. |
| `B1-ARCH-01` | [test_layer_boundaries.py](../backend/tests/architecture/test_layer_boundaries.py) (`test_r1_2_b1_execution_domain_purity_and_acyclicity`); [r1_2_b1.execution.conformance.test.ts](../apps/mobile/tests/r1_2_b1.execution.conformance.test.ts) (`ts.createSourceFile` AST & DFS acyclicity suite) | Python AST verifies zero framework/I/O/network/random/ambient-clock imports and acyclic `modules.*.domain.*` reuse. TypeScript Compiler API AST verifies zero React/UI/persistence/network/Node imports, zero `Buffer`/`process`/`fetch`/`Date.now`/`new Date()`/`Math.random`, and zero cycles across `src/domain/**`. |
| `B1-REG-01` | Full backend & mobile verification commands + real Hermes (`babel-preset-expo` + `hermesc -emit-binary`) & Node-global-stripped `node:vm` proof | Section 6 reports exact commands, cwd, counts (`352` fast backend, `19/19` Jest suites / `174` tests, `4,683,552`-byte Android Hermes bundle, `6,130 ms` pure-domain `hermesc` + Node-free VM proof). |
| `B1-REG-02` | Unchanged OpenAPI/generated types/manifest (`20261209_0008`), preserved R1.1 temporal/route/money/worker/font-layout suites | `export_openapi.py --check` PASS, `generate-api-types.mjs --check` PASS, `schema_manifest.json` remains `20261209_0008`, all 19 mobile Jest suites (including `r1.fontlayout.200.test.tsx` and `r1_1.fontlayout.200.test.tsx`) PASS; fresh vs reused DB/container/native boundary documented in Section 7. |
| `B1-HAND-01` | [r1-2-b1-domain-contract.md](r1-2-b1-domain-contract.md), [r1-2-b1-evidence.md](r1-2-b1-evidence.md) | Every checklist row and all three review findings (`F1`–`F3`) mapped; exact commit & remote CI provenance recorded; `check_repo_hygiene.py`, `test_operational_handoff.py`, and `git diff --check` pass; pre-existing local UX/`.vscode/` untouched; ready for independent re-review without self-acceptance or B2 start. |

---

## 4. Conformance Fixture Categories & Provenance ([execution-v1.json](../contracts/conformance/execution-v1.json))

- **Fixture Version / Rule Set:** `execution-conformance/v1` / `execution-rules/v1` (`658,709` bytes, **111 total vectors**).
- **Expected-Value Provenance:** All domain expectations (states, UTC instants, conflict codes, severities, encroachment minutes, signed duration/cost minor-unit deltas, shifted wall times with preserved seconds, protected item IDs, blocking codes, backup anchor sources, proposed effects, and canonical error codes) were explicitly authored from the specification clauses (`BR-04.1/3/7/9/10/13`, `BR-06.4/5/8`, `EC-04.4/6`, `EC-06.3/4/5`, `AC-04.2/23`, `AC-06.1/2/5`, `ADR-005`) plus independent F1–F3 counterexamples, and independently verified by both Python (`pytest`) and TypeScript (`Jest`) implementations with exact RFC 8785 JCS SHA-256 hash parity.

| Section in `execution-v1.json` | Vector Count | Coverage Summary |
| --- | ---: | --- |
| `jcs_hash_vectors` | 2 | Hand-written canonical JCS strings & SHA-256 digests (currency/geo strings + Unicode Vietnamese/Japanese text) |
| `effective_trip_state_vectors` | 9 | Start/end UTC boundary equality, `ACTIVE`/`COMPLETED` non-regression, `Pacific/Pago_Pago` & `Pacific/Kiritimati` invariance, `NON_UTC_NOW`, `INVALID_IANA_TIMEZONE` |
| `dst_resolution_vectors` | 6 | `America/New_York` 2026 spring-forward gap (`REJECT`, `NEXT_VALID`, `SHIFT_FORWARD`) and fall-back fold (`REJECT`, `EARLIER`, `LATER`) |
| `conflict_evaluation_vectors` | 23 | Closed holiday & non-dismissible Red, trip-only override + endpoint equality, split/cross-midnight windows, HardBooking buffer encroachment vs exact equality, `AC-04.2`, min/max endpoints (`15m`/`300m`/`12h`), category disable, dismissal & material-change re-evaluation, peak/density/meal-included tour/unlinked `FREE_REST`, pure-geometry backtracking, `EC-04.6`, explicit unknowns, date-line UTC ordering, `RELATIVE_DAY` & mixed-basis diagnostics, **+ 5 F1 DST fold & spring-forward whole-visit/override/overnight/peak vectors** |
| `ripple_shift_vectors` | 22 | `AC-06.1`, `SHORTEN`/`SKIP_TO_BACKUP`/`KEEP_NEEDS_REVIEW`, no-op, stale revision, settings/travel drift, tampered hash, protected HardBooking decision rejection, `PINNED`/`FIXED_INSTANT`/`DONE`/past/other-leg preservation, DST gap/fold choices (6), `FIXED_LOCAL` day-boundary overflow, **+ 4 F2 `RELATIVE_DAY` positive/negative unrepresentable-start fail-closed, `SKIP_TO_BACKUP` resolution, and representable end-only overflow preserving seconds** |
| `disruption_recovery_vectors` | 7 | All 4 triggers, `EC-06.3`/`EC-06.5` anchors, `UNAVAILABLE`, Must-go priority, `SHORTEN`/`DEFER_TO_DAY`/`SWAP_WITH_BACKUP`, **+ 2 F3 foreign Day-Trip and base-leg `disrupted_item_id` `CROSS_SCOPE_REFERENCE` rejections** |
| `transport_switch_vectors` | 9 | `AC-06.2` (`+25m`, `-130000`, `-330000`, `10m` HardBooking lateness), protected combined-ripple rejection, `EC-06.4` detach blocked & confirmed (`external_vendor_cancelled=false`), flexible combined switch+ripple, unknown duration/cost never `0`, cross-currency `USD->VND` FX & `CURRENCY_MISMATCH`, `EC-04.6` |
| `validation_and_bounds_vectors` | 13 | `0` and `1` items valid, invalid fixity enum, out-of-range thresholds (`14`/`301`/`1`/`13`), fabricated UTC on `RELATIVE_DAY`, `0` duration, lat `91.0`, duplicate ID, unknown leg ref, revision `0` |
| `seeded_cross_language_parity_vectors` | 20 | Deterministic seeded (`20261211`) multi-leg Ripple (10) & Disruption (10) schedules verified bit-for-bit identically in Python and TypeScript |
| **Total** | **111** | Evaluated in full (`111 / 111`, `0` skipped) by both Python and TypeScript suites |

---

## 5. Seeded Randomized Property Suite (`B1-PROP-01`)

- **Test:** `backend/tests/unit/test_r1_2_b1_execution_properties.py::test_r1_2_b1_600_seeded_randomized_ripple_and_disruption_invariants`
- **Deterministic Seed:** `20261211` (stdlib `random.Random`, zero external dependencies)
- **Scenarios Executed:** **600 nontrivial randomized multi-leg schedules** (`300` Ripple Shift + `300` Disruption Recovery; zero empty/no-op counted).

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

## 6. Local Verification Commands, Environments & Actual Results (`2026-12-14`)

**Local Environment:** Windows 11 (`win32`, `2026-12-14`, `+07:00`), Python `3.14.3` (`.venv`), `pytest 9.2.0`, `ruff`, `mypy`, Node.js `v21.4.0`, TypeScript `5.7.3`, Jest (`jest-expo 52.0.6`), Expo `52.0.49`, React Native `0.76.9` (`hermesc.exe`).

| Scope / CWD | Exact Command | Actual Outcome |
| --- | --- | --- |
| Backend (`D:\Project\TravelPartner\backend`) | `.\.venv\Scripts\ruff.exe check .` | **PASS** — `All checks passed!` |
| Backend (`D:\Project\TravelPartner\backend`) | `.\.venv\Scripts\ruff.exe format --check .` | **PASS** — `241 files already formatted` |
| Backend (`D:\Project\TravelPartner\backend`) | `.\.venv\Scripts\mypy.exe --platform linux src tests scripts` | **PASS** — `Success: no issues found in 232 source files` *(static typecheck targeting Linux; not native Linux runtime execution)* |
| Backend (`D:\Project\TravelPartner\backend`) | `.\.venv\Scripts\mypy.exe --platform win32 src tests scripts` | **PASS** — `Success: no issues found in 232 source files` |
| Backend (`D:\Project\TravelPartner\backend`) | `.\.venv\Scripts\pytest.exe tests -m "not integration" -q` | **PASS** — **`352 passed, 58 deselected, 1 warning in 71.07s`** (includes all 7 execution domain tests / 111 conformance vectors, explicit F1–F3 invariants, 600-scenario property test, and 8 architecture boundary tests) |
| Backend (`D:\Project\TravelPartner\backend`) | `.\.venv\Scripts\python.exe scripts/export_openapi.py --check` | **PASS** — `OpenAPI contract is up to date: D:\Project\TravelPartner\contracts\openapi.json` |
| Backend (`D:\Project\TravelPartner\backend`) | `Get-Content src\travel_partner\platform\schema_manifest.json` | **PASS** — `compatible_revisions: ["20261209_0008"]`, `minimum_revision: "20261209_0008"` |
| Mobile (`D:\Project\TravelPartner\apps\mobile`) | `node node_modules/typescript/bin/tsc --noEmit` | **PASS** — `0` errors |
| Mobile (`D:\Project\TravelPartner\apps\mobile`) | `node node_modules/jest/bin/jest.js --watchAll=false --runInBand` | **PASS** — **`19 passed, 19 total` test suites; `174 passed, 174 total` tests in `76.277 s`** (also passed parallel `TZ=UTC` `jest --watchAll=false`: `19/19` suites / `174/174` tests in `56.988 s`; targeted `r1_2_b1.execution.conformance.test.ts` at `4a7d47a`: `10/10` in `11.911 s`, Hermes bytecode + VM proof in `6,130 ms`) |
| Mobile (`D:\Project\TravelPartner\apps\mobile`) | `node scripts/generate-api-types.mjs --check` | **PASS** — `Generated TypeScript OpenAPI types are up to date: D:\Project\TravelPartner\contracts\generated\openapi.d.ts` |
| Mobile (`D:\Project\TravelPartner\apps\mobile`) | `node scripts/check-android-bundle.mjs` | **PASS** — `Android JS bundle export succeeded (_expo/static/js/android/entry-8b516bb9863bcc06ad97524e671f4d7c.hbc, 4683552 bytes)` (`1,266` modules) |
| Repo Root (`D:\Project\TravelPartner`) | `.\backend\.venv\Scripts\python.exe backend/scripts/check_repo_hygiene.py` | **PASS** — `Repository hygiene guard passed.` |
| Repo Root (`D:\Project\TravelPartner`) | `git diff --check` | **PASS** — exit `0`, zero whitespace/conflict issues |

### Hermes Compiler & Node-Global-Free VM Verification Note
Because B1 introduces no mobile UI imports of `@/domain/schedule` (deferred to B5), `check-android-bundle.mjs` validates the existing app entry bundle while `r1_2_b1.execution.conformance.test.ts` additionally transpiles the entire 10-file pure domain transitive closure through Expo's `babel-preset-expo` (`engine: "hermes"`), compiles it to Hermes bytecode via `hermesc -emit-binary` (`win64-bin/hermesc.exe` on Windows; `linux64-bin/hermesc` on Ubuntu Linux CI), and executes `computeEffectiveTripStateTs`, `AC-06.1`, and `AC-06.2` inside a `node:vm` sandbox stripped of all Node globals (`Buffer`, `process`, `require`, `global`, `crypto`, `TextEncoder`, `fetch`). No physical Android/iOS device Hermes VM execution is inferred from compiler or Node VM checks.

---

## 7. Remote Native-Linux GitHub Actions CI Provenance & Fresh vs Reused Boundary

### Remote GitHub Actions CI (Native `ubuntu-latest` Linux)
| Commit | Workflow | Run ID & Link | Job(s) | Status / Conclusion |
| --- | --- | --- | --- | --- |
| `0f97028` *(F1–F3 fix)* | `Backend CI Harness` | [`49192625876`](https://github.com/trquoctoann/TravelPartner/actions/runs/49192625876) | `151331151113` (`backend-container-and-security`), `151331151379` (`backend-checks`), `151331151370` (`backend-db-integration`) | **completed / success** (all 3 jobs green; covers latest backend source/tests/fixtures) |
| `0f97028` *(F1–F3 fix)* | `Repository Hygiene Guard` | [`49192625889`](https://github.com/trquoctoann/TravelPartner/actions/runs/49192625889) | `151331151013` (`forbid-local-paths`) | **completed / success** |
| `0f97028` *(F1–F3 fix)* | `Mobile Foundation CI` | [`49192625902`](https://github.com/trquoctoann/TravelPartner/actions/runs/49192625902) | `151331150964` (`mobile-checks`, step 9 hit `15s` default Jest timeout on the Hermes pure-domain bundle test under 2-vCPU CI contention) | **completed / failure** *(remediated in `4a7d47a`)* |
| `4a7d47a` *(Hermes test timeout fix)* | `Mobile Foundation CI` | [`49193496993`](https://github.com/trquoctoann/TravelPartner/actions/runs/49193496993) | `151333945134` (`mobile-checks`, native Linux Node 22 `tsc` + 19-suite Jest incl. `linux64-bin/hermesc` + Android Hermes bundle) | **completed / success** |
| `4a7d47a` *(Hermes test timeout fix)* | `Repository Hygiene Guard` | [`49193497075`](https://github.com/trquoctoann/TravelPartner/actions/runs/49193497075) | `151333945323` (`forbid-local-paths`) | **completed / success** |

*(Prior baseline CI runs at `b26a31c`: `Repository Hygiene Guard` [`48739882237`](https://github.com/trquoctoann/TravelPartner/actions/runs/48739882237), `Mobile Foundation CI` [`48739882279`](https://github.com/trquoctoann/TravelPartner/actions/runs/48739882279), `Backend CI Harness` [`48739882405`](https://github.com/trquoctoann/TravelPartner/actions/runs/48739882405) — all completed / success.)*

### Fresh vs Reused Verification & Local Service State
- **Freshly Executed:** All pure-domain unit, 111-vector cross-language conformance (including all 11 F1–F3 regression vectors), 600-scenario property, Python/TypeScript AST/cycle boundary, Hermes `hermesc` + Node-free VM runtime, full fast backend (`352` tests), full mobile Jest (`19` suites / `174` tests), OpenAPI/API-type drift, Android Hermes bundle, and repository hygiene checks were executed fresh locally AND on remote native-Linux GitHub Actions CI (`0f97028` / `4a7d47a`).
- **Reused Locally (Justified by Zero Diff):** Local Docker Desktop daemon was not running during the `2026-12-14` fix session (`0` local database or Redis container operations executed) because B1 touched zero migrations, ORM models, repositories, SQL/RLS policies, worker processes, or API/Sync wire paths. Local PostgreSQL integration checks (`58` deselected locally) remain reused from locally accepted `R1.2-B0` (`05c6435`), and fresh remote native-Linux PostgreSQL integration (`backend-db-integration`, job `151331151370` in run `49192625876`) passed on `0f97028`.
- **Unchanged Platform Deferrals / Out-of-Scope Gates:** Physical Android/iOS device runtime checks, ADB builds, cloud deployment, and B2–B6 runtime feature wiring remain outside B1 scope.

---

## 8. Remaining Gates
1. Independent Architect/Reviewer re-review and acceptance decision for `R1.2-B1` (`05c6435..HEAD`, specifically verifying closure of `F1`–`F3` in `0f97028` and `4a7d47a`).
2. `R1.2-B2` remains unstarted pending B1 acceptance and explicit assignment.
