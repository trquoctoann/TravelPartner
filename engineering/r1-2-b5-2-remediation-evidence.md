# R1.2-B5.2 — F1/F2/F3 remediation evidence

> **Final independent disposition — 2026-12-16: ACCEPTED LOCALLY at `5f69ff731802d342c49a58e12bc534d3c3b361cd`**, source `550f031`. B52-F1/F2/F3 CLOSED; 24/24 bounded criteria PASS. The [final independent review](r1-2-b5-2-final-review-2026-12-16.md) records fresh reviewer results and exact-source CI. READY/CHANGES REQUESTED statements below describe the original submission checkpoint and are retained as history.

2026-12-16, Asia/Bangkok. **READY FOR INDEPENDENT RE-REVIEW — R1.2-B5.2.** The independent decision remains **CHANGES REQUESTED** until the Architect/Reviewer re-reviews this submission. This report does not close findings or change checklist dispositions on the reviewer's behalf.

Entry/base: `cc4426531b809a778e270c5d0bdf711553f19053` on `main`. The entry index was empty and only `.vscode/` was untracked. The 36 English documents published in that commit are retained. The reviewed source/head remain historical `cdc3c2c` / `212c420`; this remediation does not rewrite their [review](r1-2-b5-2-review-2026-12-16.md), [original evidence](r1-2-b5-2-evidence.md), source manifest or failed receipts. No applicable ancestor/repository AGENTS.md was found. `.vscode/`, ignored Vietnamese `docs/`, and existing `.local/` review material are preserved.

The bounded [assignment](r1-2-b5-2-implementation-prompt.md), [mapping](r1-2-b5-2-mapping.md), [checklist](r1-2-b5-2-acceptance-checklist.md), DUX-02/04 and accepted B4 contracts still govern. No B5.3/B5.4/B6, backend/domain/protocol/schema, dependency, native configuration, frozen design or deployment work is included.

## Corrections submitted

| Finding | Resulting behavior | Production source and regression proof |
| --- | --- | --- |
| B52-F1, P2 | Editing duration on FIXED_INSTANT recomputes the proposed end from the unchanged exact start. Editing either explicit UTC boundary derives the displayed duration with B4's existing whole-minute projection; both instants retain their seconds. Incoherent retained drafts and invalid intervals cannot save. The domain adapter's end-instant authority is unchanged. | [ScheduleActivityScreen](../apps/mobile/src/features/plan/screens/ScheduleActivityScreen.tsx): `instantDuration`, `updateInstant`, coherence validation. [Production journeys](../apps/mobile/tests/r1_2.b5_2.journeys.test.tsx) prove 60 → 30 minutes in inline review, normalized SQLite overlay and the single queued update (`01:00:17Z` → `01:30:17Z`); explicit `01:05:19Z` → `01:50:41Z` preserves seconds and projects 45 minutes; an old mismatched RAM draft stays editable and blocked until reconciled. |
| B52-F2, P2 | Places list/detail share a read-only current-visit predicate: scheduled plan status, non-skipped execution, non-deleted record and actual day/visit context. A skipped/unscheduled retained record appears as labeled history, not Scheduled. A separate surviving visit still shows its own exact repeated visit/day/DayTrip identity. Saved priority remains independent. | [Place visit presentation](../apps/mobile/src/features/places/placeVisitPresentation.ts), [TripPlacesScreen](../apps/mobile/src/features/places/screens/TripPlacesScreen.tsx). History-only and mixed live/history journeys assert both detail and list output, unchanged retained normalized rows and zero queued operations. Linked child-place visits use the same accepted place-reference semantics. |
| B52-F3, P3 | Plan-origin picker/private/duplicate/activity routes carry only the bounded `returnTo=plan` flag. Explicit Cancel clears the activity draft, restores its original exact context and dismisses to Plan; initial day/visit/scroll are retained. Places-origin Cancel still returns to detail. Router Back continues to retain the draft and return through the actual stack. | [DayPlanScreen](../apps/mobile/src/features/plan/screens/DayPlanScreen.tsx), [TripPlacesScreen](../apps/mobile/src/features/places/screens/TripPlacesScreen.tsx), [activity wrapper](../apps/mobile/app/trips/[tripId]/plan/activity.tsx), [private-place wrapper](../apps/mobile/app/trips/[tripId]/places/add.tsx). Three actual Plan-origin journeys cover ordinary/private/duplicate continuation, plus Back → reopen → explicit Cancel. Cancel queues no schedule operation; earlier authorized private-place/intent operations survive. The original Places-detail Cancel assertion is retained. |

The runtime, queue, normalized store and domain adapters are unchanged. No SQL, new cache, endpoint, force-apply path or execution action was added. All writes still use accepted atomic B4 adapters and source guards. Shared scalable fields, busy/focus/error behavior and the Monochrome Journeys hierarchy remain in place. New return parameters contain no draft text, notes or credentials.

## Verification provenance and failures

Mobile cwd: `D:\Project\TravelPartner\apps\mobile`. Repository/document/probe cwd: `D:\Project\TravelPartner`. Real SQLite/Python child-process tests use approved local execution outside the sandbox; no phone, native raster/IME, participant or new native compile result is inferred.

- Before production edits, `node node_modules/jest/bin/jest.js --watchAll=false --runInBand r1_2.b5_2.journeys --testNamePattern='B52-F'` reproduced **7 failed / 20 skipped**, 11.799s. These reproduce duration-only, boundary coherence, history-only/mixed scheduling labels and all three Plan-origin Cancel paths. The baseline receipt is `.local/b52-remediation/regressions-before.log`.
- After the corrections, the complete B5.2 suite at that stage passed **27/27**, 38.486s (`journeys-after.log`). Two additional draft/Back cases were then added; this intermediate pass is not substituted for final full-suite proof.
- The reviewer's three intended-result probes were copied unchanged into `.local/b52-remediation/` and rerun with their real production-route/runtime/SQLite fixture. **3/3 passed**, 37.22s (`independent-probes-after.log`); final-source replay also passed **3/3**, 7.04s (`independent-probes-final.log`). This is producer replay of independent probes, not a new independent acceptance decision. The original `.local/b52-review/` probes, receipts and observations were not overwritten. The replay's own observations remain ignored. The probe config's existing Expo `EXPO_OS` warning is retained separately from the clean full-suite act checks.
- The first fresh full run (`full.log`) returned **2 failed / 257 passed**, 28 suites, 173.58s. F1/F2/F3 and all 29 B5.2 cases passed; the failures were existing React act guards in the R1.1 candidate race and R1 dirty TripDetail save. Their behavior assertions remain intact. The candidate race now observes its real pending queue inside awaited act while the guarded-error refresh settles. The dirty TripDetail case now waits for the actual coordinator to finish its final pull and reach idle, beyond the earlier entity ACK badge.
- The next full run (`full-final.log`) returned **1 failed / 258 passed**, 28 suites, 129.645s, exposing a test-scaffolding mistake in the first idle assertion: the MiniTrips fixture does not render a sync line. The final version observes actual `useAppRuntime().isSyncing` and `lastSyncResult` without adding a synthetic control or weakening the original dirty-input/save assertions.
- Final exact standalone command (`full-verified.log`) passed **28/28 suites, 259/259 tests, 121.095s**, including all 29 B5.2 cases. No React act warning appears. This run uses the completed source and supersedes the failed full attempts without erasing them.

No warnings or assertions are suppressed, and no isolated pass is represented as a full run. Existing Node `punycode` deprecation and ordinary Git LF/CRLF notices are retained in local receipts. Existing accepted B1/B4/R1.1/B5.1 assertions are preserved; the two old-test edits only extend asynchronous observation/settling.

## Final receipts

| Command | Result |
| --- | --- |
| `node node_modules/typescript/bin/tsc --noEmit` | PASS on final production and test source. |
| `node scripts/generate-api-types.mjs --check` | PASS; generated OpenAPI types up to date. |
| `node node_modules/jest/bin/jest.js --watchAll=false --runInBand` | **PASS, 28 suites / 259 tests, 121.095s**, approved local child-process access; no React act warning. |
| `node node_modules/expo/bin/cli config --json` | PASS, telemetry disabled for that process. |
| `node scripts/check-android-bundle.mjs` | PASS on final production source: `entry-6fbcd59d017fc9056e3a333efb8e1a3c.hbc`, **5,409,097 bytes** (`hermes-final.log`). Earlier corrected-source export was `entry-e5d3dd9c7612482178783333e57edb1d.hbc`, 5,408,980 bytes, before the truthful retained-timing label clarification. |
| `backend/.venv/Scripts/python.exe -m pytest backend/tests/unit/test_operational_handoff.py -q` / root | PASS, **3 tests**, 0.63s before final receipt updates; publication reruns **3 tests**, 0.53s and final **0.63s**. |
| `backend/.venv/Scripts/python.exe backend/scripts/check_repo_hygiene.py` / root | PASS. |
| `git diff --check` / root | PASS; existing LF/CRLF notices retained. |

English evidence and a [separate remediation source manifest](r1-2-b5-2-remediation-source-manifest.json) identify this submission. The original 27-file source manifest stays bound to its original source commit. Focused commits and a normal push to the existing `origin/main` follow the owner's standing authorization; no ignored Vietnamese documents, local probes or `.vscode/` files enter the index. Exact source commit and publication checks are recorded in the Git provenance addendum; final HEAD/push outcome is reported in the chat. No source-matched remediation CI result is claimed at this local-verification checkpoint.

B5.2 remains unaccepted pending independent re-review. B5.3, B5.4, B6, earlier acceptances and all held/platform deferrals remain as recorded in the [review register](review-register.md).

## Git provenance

Source commit **`550f031a2f3737eccf08482999b1f326a3db2101`** (`fix(mobile): address B5.2 duration, place history and cancel findings`) follows `cc44265`. Its index was checked against exactly the manifest's nine mobile source/test paths plus the bounded mapping update before committing. Those LF-normalized file hashes match the verified working source and committed blobs. No application changes follow that commit in this handoff.

A separate evidence commit contains only this report, its remediation manifest and the historical evidence's handoff link. It does not edit the independent review, checklist, review register or original source manifest; those files remain byte-equivalent to the entry baseline after LF normalization. Local link, hygiene, whitespace and index checks verify the publication boundary. Ignored documents/probes and `.vscode/` remain local. The final evidence commit and verified remote HEAD are reported in the chat after the normal push.

## Independent Re-review Result

All three unchanged original independent correctness probes now PASS (32.418s); fresh independent full Jest PASS (28 suites, 259 tests, 129.883s), with the new 29-case B5.2 suite and existing regressions intact. Type/API/config and fresh Hermes pass; reviewer bundle receipt is **5,409,008 bytes**, distinct from the producer receipt above. Handoff/hygiene/whitespace/link and nine-file source-manifest checks pass. Public GitHub API verifies Mobile run `49699463816`, guard `49699463828` and Backend CI Harness `49699463932` completed/success on exact reviewed evidence HEAD `5f69ff731802d342c49a58e12bc534d3c3b361cd`. No new finding or physical/native/participant result is claimed. B5.1 and earlier acceptances remain intact; B5.3 requires a separately bounded assignment, with B5.4/B6 and held features unchanged.
