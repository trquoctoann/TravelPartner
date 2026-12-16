# R1.2-B5.2 — Final Independent Review and Local Acceptance

2026-12-16, Asia/Bangkok. **ACCEPTED LOCALLY at `5f69ff731802d342c49a58e12bc534d3c3b361cd`**, application/test source `550f031a2f3737eccf08482999b1f326a3db2101`. **B52-F1/F2/F3 are CLOSED; all 24 bounded checklist criteria PASS.** No new blocking or nonblocking finding was identified in this two-commit re-review. This accepts the assigned planning/comparison/Places presentation slice, not integrated B5/R1.2 release certification.

The [initial review](r1-2-b5-2-review-2026-12-16.md), failed independent probes and submitted failed/rerun history remain historical. This decision supersedes their acceptance disposition without rewriting them. B5.1 stays accepted at `12ed703`, B51-F1/F2 closed; B4 and all earlier engineering/DUX acceptances, native/offline/security/domain boundaries and platform deferrals remain intact. The historical R1.1 checklist P3 was already closed by its runbook label; this review does not reopen it.

## Exact reviewed range and scope

Reviewed exactly the two newest commits after the documentation-only baseline `cc4426531b809a778e270c5d0bdf711553f19053`:

| Commit | Inspected scope |
| --- | --- |
| `550f031a2f3737eccf08482999b1f326a3db2101` | F1/F2/F3 production fixes, nine mobile source/route/test files and bounded mapping addendum |
| `5f69ff731802d342c49a58e12bc534d3c3b361cd` | Remediation evidence/manifest and historical-evidence handoff link; reviewed HEAD |

Actual Git status/index/history and newer changes were inspected. No applicable AGENTS.md was found in ancestors or the affected repository tree. Entry worktree has only user `.vscode/` untracked; it is hash-preserved. The [nine-file remediation manifest](r1-2-b5-2-remediation-source-manifest.json) independently matches the LF-normalized application/test bytes. The original source manifest remains tied to `cdc3c2c` and is not repurposed as the current manifest.

This range changes no backend, contracts, dependencies, native configuration/plugins, workflows, domain/runtime/store/queue implementation, frozen prototypes or brand sources. The reviewer made no application/submitted-test fix. English acceptance/status records are published separately under the existing documentation authorization; local Vietnamese `docs/`, ignored `.local/` receipts and `.vscode/` are excluded. No implementation batch beyond B5.2 was started.

## Findings closed

### B52-F1 — Coherent FIXED_INSTANT interval edits

[ScheduleActivityScreen](../apps/mobile/src/features/plan/screens/ScheduleActivityScreen.tsx#L26) retains the accepted adapter's end-instant authority and whole-minute duration projection. [Duration edits](../apps/mobile/src/features/plan/screens/ScheduleActivityScreen.tsx#L106) now recalculate the proposed end from the exact start; explicit boundary edits derive duration from the entered interval. [Coherence validation](../apps/mobile/src/features/plan/screens/ScheduleActivityScreen.tsx#L120) blocks invalid intervals and a restored draft whose duration disagrees with its boundaries, preserving editable input.

The **unchanged original independent production-route/AppProviders/SQLite probe** now proves: entering 30 changes the inline review to 30 minutes; start remains `2026-12-02T01:00:17Z`; end becomes `2026-12-02T01:30:17Z`; the actual normalized overlay is 30 minutes; and exactly one queued update carries that coherent interval. The prior expected-30/received-60 correctness failure is resolved.

New submitted [production journeys](../apps/mobile/tests/r1_2.b5_2.journeys.test.tsx#L444), executed in the fresh full suite, additionally verify explicit `01:05:19Z` → `01:50:41Z` boundaries keep both instants' seconds and project the accepted 45 minutes, invalid duration cannot save, and a mismatched retained draft remains blocked until corrected. Domain/adapter semantics were not changed to hide a form defect. **CLOSED.**

### B52-F2 — Current visits distinguished from retained history

The shared read-only [place-visit helpers](../apps/mobile/src/features/places/placeVisitPresentation.ts#L3) include direct/child place references and require current scheduled, non-skipped, non-deleted records with actual day/visit context. [Places detail and list](../apps/mobile/src/features/places/screens/TripPlacesScreen.tsx#L36) use the same predicate. Noncurrent records remain visible under truthful retained/history labels; the implementation does not delete history or mutate saved intent while browsing.

The unchanged independent probe with `SKIPPED / UNSCHEDULED` and Backup now renders **Not in your day plan** plus **History: Skipped · Unscheduled · Day 2**, and queues nothing. Submitted [history-only and mixed live/history journeys](../apps/mobile/tests/r1_2.b5_2.journeys.test.tsx#L471) pass for list and detail: the independent current Day 4 / `tokyo-b` / exact DayTrip visit remains Scheduled while the Day 2 history does not, saved priority remains independent, and retained normalized rows and zero-write reads are verified. **CLOSED.**

### B52-F3 — Explicit Cancel restores the originating Plan day

Plan-origin picker, ordinary rest/edit and private/duplicate continuations pass the bounded `returnTo=plan` intent. The [activity route](../apps/mobile/app/trips/[tripId]/plan/activity.tsx#L9) supplies it to [explicit Cancel](../apps/mobile/src/features/plan/screens/ScheduleActivityScreen.tsx#L258), which clears that unsaved activity draft, restores the initial exact context and dismisses to Plan. Places-origin Cancel keeps its detail return. Android/router Back remains draft-preserving rather than being treated as explicit cancellation.

The unchanged independent probe now finds the originating Day 2 heading, no picker and zero queue operations. Submitted [ordinary/private/duplicate cancellation journeys](../apps/mobile/tests/r1_2.b5_2.journeys.test.tsx#L487) verify original visit/transfer side/scroll, no schedule write and preservation of earlier authorized place/intent writes. A [Back/reopen/Cancel journey](../apps/mobile/tests/r1_2.b5_2.journeys.test.tsx#L518) verifies the draft survives Back and is discarded only by explicit Cancel. The existing Places-detail return assertion also passes. **CLOSED, including the nonblocking P3.**

## Fresh independent verification

All application/test bytes remain those of the submitted commits. Full and independent-probe fixture runs used approved local Python/SQLite child-process access. No phone, APK install, physical raster/IME/TalkBack/keyboard-focus or participant result is claimed.

| Command / cwd | Fresh reviewer result |
| --- | --- |
| `node node_modules/jest/bin/jest.js --watchAll=false --runInBand` / `apps/mobile` | **PASS, 28/28 suites, 259/259 tests, 129.883s**. Includes all 29 B5.2 cases, earlier B1/B4/R1.1/B5.1 regressions and both amended old-test settling checks. No React `act()` warning in the full run; existing Node `punycode` deprecation retained. |
| Original independent intended-result probes, copied unchanged / repository root | **PASS, 3/3, 32.418s**. Actual production route wrappers, AppProviders, authorized SQLite/v3 data; exact corrected queue/store/navigation observations recorded. The copied probe file is byte-identical to the prior failing review harness. |
| `node node_modules/typescript/bin/tsc --noEmit` / `apps/mobile` | **PASS** |
| `node scripts/generate-api-types.mjs --check` / `apps/mobile` | **PASS**, generated OpenAPI types up to date |
| `node node_modules/expo/bin/cli config --json` / `apps/mobile` | **PASS**, telemetry disabled for this process |
| `node scripts/check-android-bundle.mjs` / `apps/mobile` | **PASS**, fresh `entry-6fbcd59d017fc9056e3a333efb8e1a3c.hbc`, **5,409,008 bytes**. Producer's separate receipt is 5,409,097 bytes; no byte-identity claim is made. |
| `backend/.venv/Scripts/python.exe -m pytest backend/tests/unit/test_operational_handoff.py -q` / root | **PASS, 3 tests, 0.61s** before status reconciliation; final documentation validation recorded at publication |
| Repository hygiene, whitespace, remediation manifest, review links and entry-file preservation | **PASS**; ordinary Git line-ending notices are distinct from whitespace failures |

The first full-suite/config launch attempts could not open redirection paths while the ignored receipt directory was being prepared; the test/config processes did not run on those attempts. After creating the directory sequentially, the actual runs above complete and pass. A preliminary editor-hash read used the mobile cwd; the correct root hash was then captured and verified. These are reviewer setup corrections, not product-test failures. The separate ignored probe config retains its Expo `EXPO_OS` transform warning and Node deprecation; no warnings were suppressed or described as native validation.

Both old-test changes were inspected: the dirty TripDetail case now observes real runtime idle/result after ACK, and the candidate guarded-error case keeps its real queue read within an awaited React scope. Existing behavior assertions remain intact. No warning suppression or regression assertion removal was found. Producer failures, diagnostic passes and corrected test-scaffolding attempts in the [remediation evidence](r1-2-b5-2-remediation-evidence.md) remain producer history; they are not relabeled as independent runs.

Fresh read-only GitHub API metadata verifies completed/success workflows on the exact published evidence HEAD **`5f69ff731802d342c49a58e12bc534d3c3b361cd`**, whose application/test tree matches the remediation manifest:

- [Mobile Foundation CI, run 49699463816](https://github.com/trquoctoann/TravelPartner/actions/runs/49699463816).
- [Repository Hygiene Guard, run 49699463828](https://github.com/trquoctoann/TravelPartner/actions/runs/49699463828).
- [Backend CI Harness, run 49699463932](https://github.com/trquoctoann/TravelPartner/actions/runs/49699463932).

No broader backend/PostgreSQL suite, native compilation or device run was repeated locally for this bounded UI remediation. The API metadata verifies the remote backend workflow's conclusion only; it is not a claim of a fresh local backend run. Local ignored receipts are `.local/b52-rereview/mobile-full.log`, `independent-probes.log`, `observations.json`, `hermes.log`, `expo-config.json`, `ci.json`, the unchanged probe/config and entry hashes. They remain unpublished. Original failing receipts under `.local/b52-review/` are retained.

## Checklist disposition and next step

All **24 [checklist rows](r1-2-b5-2-acceptance-checklist.md) PASS** within the assigned source/host/CI scope. The prior 5 UNMET / 19 PENDING disposition is historical. The original full implementation review and its retained source/route/data/security/zero-write/layout evidence, the exact remediation diff and new full regression result together support acceptance:

| Criteria | Acceptance basis |
| --- | --- |
| ENTRY, MAP, DESIGN | Exact baseline/history/scope and source manifest; original route/component mapping and frozen source/host layout comparison retained; no design/runtime authority expansion |
| COMPARE, CHOSEN, ADOPT | Retained original independent review and production comparison/adoption/current-identity/obsolete-basis/zero-write journeys in the fresh suite |
| DAYS, PLAN, PICKER | Exact visit/day/DayTrip/transfer and normalized availability, all-days and read-only guards retained; F3 Cancel/Back/private continuations independently verified |
| PLACES, SAVE, IDENTITY | F2 list/detail history-only and mixed visits pass; saved-versus-scheduled, duplicate/private identity, exact return-day-trip and atomic Backup behaviors retained |
| ACTIVITY, IMPACT, TIME, MONEY | F1 coherent instant edits and seconds/drafts pass; ordinary atomic one-save/source/Red/DST guards and exact-money/unknown/baseline regressions retained |
| ASYNC, SEC, SYNC, FORM | Source-generation, real lock/reauth/account/revocation, scoped drafts, pending dependencies and stable live reflow journeys pass; no new queue/clock/cache |
| LAYOUT, JOURNEY, REG, HAND | Complete submitted 360/407dp × 100/145/200% host matrix, actual production-wrapper/SQLite journeys, full fresh checks, exact-source CI and English provenance |

This acceptance does not certify physical Android pixels/glyphs/IME/accessibility, clock/reboot/security/SLA drills or representative-user usability. B6 retains those gates. Monochrome Journeys revision 3, accepted DUX-01–04 and the bounded DUX-05 handoff remain unchanged. Native dark-mode/launcher and held R1.3+ features remain held.

**Next: prepare a bounded B5.3 implementation prompt and checklist** for interactive Today, delay/Ripple/disruption/transport, protected booking/lodging/checklist/lifecycle and assigned recovery surfaces using the accepted B4 adapters and DUX-04 semantics. B5.2's prerequisite gate is satisfied; B5.3 implementation is not started by this review. B5.4 integrated acceptance and B6 remain separately gated.
