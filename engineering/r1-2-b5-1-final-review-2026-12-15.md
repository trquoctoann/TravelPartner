# R1.2-B5.1 — Final Independent Review

2026-12-15, Asia/Bangkok. **ACCEPTED LOCALLY at `12ed703431ad7519fffc43b3785cc115dd5410e3`.** B51-F1 and B51-F2 are closed; the previously unmet standalone Jest check now passes. No new blocking finding was identified in the four submitted commits. All 22 [checklist](r1-2-b5-1-acceptance-checklist.md) criteria pass within the assigned source/host/CI evidence boundary. Physical product-native and participant gates remain B6.

This supersedes the acceptance decision in the [initial review](r1-2-b5-1-review-2026-12-15.md), preserving that report and its failed receipts as history. B4 remains accepted at `941568808b18fafedc2821b38189eaa93aeaadbc`, with B4-F1–F8 closed. Earlier engineering/DUX acceptances, native/offline/security/domain contracts and the historical nonblocking R1.1 checklist P3 are unchanged.

## Reviewed commits and scope

Reviewed exactly `92e5450fc72a9e69138c08ebd63e4509760d9fba..12ed703431ad7519fffc43b3785cc115dd5410e3`:

| Commit | Independently inspected change |
| --- | --- |
| `6a780921a67862a913a0b91be2619f6ae5198173` | Boundary-local dates, approved Overview hierarchy and attachment-scoped sync-busy cleanup; initial remediation regressions |
| `b80a26fc4ec4dba66e27468f0e0ba23b02ff3f41` | Deterministic post-load markers in B5.1 journeys/layout checks |
| `1261f7930703f26e312a4821cbd61b6450ac9444` | Post-sync ready-button assertions before old Trips/R1.1 journeys unmount; final submitted application/test source |
| `12ed703431ad7519fffc43b3785cc115dd5410e3` | Evidence, intermediate failures and final source-matched CI receipts |

The last production change is `6a78092`; tests finish at `1261f79`; reviewed HEAD is the evidence commit `12ed703`. Nine files change. No applicable AGENTS.md was found in repository/ancestor searches. Entry Git status/history and newer changes were inspected; reviewer/UX/user files and `.vscode/` were preserved. There are no changes in this range to backend, contracts, dependencies, app configuration, native plugins, workflows, frozen prototypes or brand sources. Nothing under ignored `docs/` or `.local/` is tracked. The index remains empty. The reviewer changed only English review/status records and ignored probe receipts, without fixing application/submitted test code or staging, committing or pushing.

## Findings closed

### B51-F1 — Boundary-local calendar dates

[formatBoundaryLocalDate / formatTripDateSpan](../apps/mobile/src/features/trips/tripHelpers.ts#L109) now converts each UTC instant with its own accepted IANA boundary timezone using existing domain helpers. Both [Trips](../apps/mobile/src/features/trips/screens/TripsListScreen.tsx#L55) and [Overview](../apps/mobile/src/features/trips/screens/TripOverviewScreen.tsx#L438) pass the respective zones. Partial/unset dates remain explicit. A missing or invalid zone produces a labeled UTC date rather than a device/home-zone substitution; this is presentation fallback, not a new storage or clock authority.

The original independent counterexample was rerun against the actual production Overview route, ExpoRoot, AppProviders and a real on-disk SQLite/v3 snapshot fixture:

| Boundary | Stored instant and own zone | Actual corrected display |
| --- | --- | --- |
| Start | `2026-10-09T15:00:00Z`, `Asia/Tokyo` | `2026-10-10` |
| End | `2026-10-17T15:00:00Z`, `Asia/Seoul` | `2026-10-18` |

The rendered span is **`2026-10-10 to 2026-10-18`** at both 100% and 200%. Submitted unit and production-router regressions also pass for negative offsets, differing boundary zones, start-only and unset dates on Trips and Overview. **CLOSED.**

### B51-F2 — Approved Overview hierarchy

[TripOverviewScreen](../apps/mobile/src/features/trips/screens/TripOverviewScreen.tsx#L509) restores header/phase/date → neutral destination cover → trip facts → current route → compact forecast/original budget and distinct review/conflict counts → applicable notices → primary continuation → secondary links → quiet sync line → trip navigation. This matches the frozen order in [DUX-03](ux/prototypes/dux-03-core.js#L94) and [DUX-01](ux/prototypes/dux-01-journeys.js#L84), retaining the DUX-02 system font and DUX-04 identity corrections. No new concept or synthetic trip photography is introduced.

Independent production-router host renders at 360dp, scales 1 and 2, assert every section's presence and increasing order, including the cover, review notice, primary CTA and footer. The compact budget strip reaches the read-only Money route in submitted integration tests. Full layout tests cover the ten migrated screens at 360/407dp × 100/145/200%. These are source/host assertions; they do not certify physical Android pixels, glyphs, touch bounds, IME or assistive-technology behavior. **CLOSED within the assigned presentation evidence scope.**

### Standalone verification — settled without removing checks

The [provider change](../apps/mobile/src/bootstrap/providers.tsx#L955) clears account-scoped busy state when account views clear and guards the [old sync completion](../apps/mobile/src/bootstrap/providers.tsx#L1563) by its runtime attachment sequence. A completed old attachment cannot reset a newer attachment's busy flag. Existing storage/security/coordinator ownership is retained.

The B5.1 security journey now waits for an actual sync result plus idle state after reauthentication/account switch. Post-load screen checks wait for loaded facts instead of a fixed 25ms delay. Old Trips/R1.1 tests retain their assertions and additionally wait for the sync button to become enabled before unmounting. Inspection found no removed behavior assertion or warning suppression. The fresh full standalone run passes **27/27 suites, 230/230 tests**, including the previously failing lock/draft/account-switch journey and R1.1 suite. No React `act()` warning appears in that full run. **CLOSED.** The original 227/228 full-run failure and isolated pass, and producer-reported intermediate CI failures, remain historical evidence rather than being relabeled green.

## Independent verification

Commands ran on the reviewed working tree, with no application/test worktree modifications. Local SQLite fixture checks required local child-process access. No physical phone, APK installation or deployment was used.

| Check / cwd | Fresh reviewer result |
| --- | --- |
| `node node_modules/jest/bin/jest.js --watchAll=false --runInBand` / `apps/mobile` | **PASS**, 27 suites, 230 tests, 94.437s; no React `act()` warning. Node's existing `punycode` deprecation is retained in the receipt. |
| Independent production-router/SQLite probe / repository root | **PASS**, 2/2 cases, 3.912s: corrected original local dates and complete section order at 360dp × 100/200%. The earlier unchanged observational probe also passed; its old section identifiers were then updated in the ignored reviewer harness for explicit new-order assertions. |
| `node node_modules/typescript/bin/tsc --noEmit` / `apps/mobile` | **PASS** |
| `node scripts/generate-api-types.mjs --check` / `apps/mobile` | **PASS**, generated OpenAPI types up to date |
| `node node_modules/expo/bin/cli config --json` / `apps/mobile` | **PASS**, telemetry disabled for this process |
| `node scripts/check-android-bundle.mjs` / `apps/mobile` | **PASS**, fresh `entry-b7f9e18f5141117480ef732a491d319c.hbc`, **5,306,378 bytes**; reviewer receipt differs by one byte from the producer's 5,306,377-byte receipt and is reported independently |
| `backend/.venv/Scripts/python.exe -m pytest backend/tests/unit/test_operational_handoff.py -q` / root | **PASS**, 3 tests, 0.45s |
| `backend/.venv/Scripts/python.exe backend/scripts/check_repo_hygiene.py` / root | **PASS** |
| `git diff --check`, review-document links, checklist/status and scope preservation | **PASS**; routine existing LF/CRLF notices are not whitespace errors |

The separate ignored probe config retains an Expo `EXPO_OS` transform warning and Node deprecation in its log; neither is suppressed or represented as a clean native-app run. Its two assertions pass without a React `act()` warning. The authoritative full app-config suite above passes independently.

Public GitHub Actions run HTML was freshly fetched read-only; Success status, exact `1261f7930703f26e312a4821cbd61b6450ac9444` commit links and job IDs were independently verified:

| Workflow | Source-matched result |
| --- | --- |
| [Mobile Foundation CI run 49528542016](https://github.com/trquoctoann/TravelPartner/actions/runs/49528542016) | **Success**, job `152486403103` |
| [Repository Hygiene Guard run 49528541785](https://github.com/trquoctoann/TravelPartner/actions/runs/49528541785) | **Success**, job `152486402186` |

Ignored reviewer receipts: `.local/b51-rereview-mobile.log`, `.local/b51-rereview-hermes.log`, `.local/b51-rereview/probes-final.log`, `observations.json`, `expo-config.json`, `ci.json`, fetched run HTML and `entry-files.json` in the same review directory. They remain local and are not portable committed evidence. Producer parallel/TZ=UTC runs are recorded in the [implementation evidence](r1-2-b5-1-evidence.md); the reviewer did not repeat or relabel them as fresh independent runs. Full backend/PostgreSQL/native compile/security-device work was not repeated for this bounded frontend remediation.

## Checklist disposition and retained limits

| Criteria | Acceptance basis |
| --- | --- |
| ENTRY, DATA, ASYNC, SEC | Entry/scope audit, inspected runtime attachment guard and retained prior review, full B4/auth/storage/router regressions plus production async/lock/account journeys |
| DESIGN, OVERVIEW | Both reproduced P2 findings closed by inspected source, independent production host receipts and submitted regression coverage |
| THEME, CONTROL, BRAND | Previously reviewed shared design/token/contrast/control/brand implementation retained unchanged; full theme/control/font suites pass |
| TRIPS, CREATE, DETAILS, NAV, CONTINUE | Retained initial review plus full production-wrapper/SQLite creation, metadata return, zero-write cancel/read and navigation journeys |
| TODAY, MONEY, SYNC | Accepted B4 read authority and recovery boundaries retained; exact-money, availability, pending/conflict and read-only journeys pass |
| FORM, LAYOUT, JOURNEY | Draft/input/reflow guards and ten-screen × six width/font combinations pass; normal/large Overview order independently rechecked |
| REG, HAND | Fresh standalone/type/drift/config/Hermes/doc/hygiene checks, exact-source CI, English provenance and preserved failed history |

**22 PASS, 0 UNMET, 0 PENDING** applies to B5.1's bounded implementation review, not integrated B5/R1.2 release certification. The frozen Monochrome Journeys revision 3 concept remains accepted. No physical/native-pixel, TalkBack/hardware-focus, real IME, clock/reboot/security drill or first-time-user participant success is claimed. Native launcher/dark mode and all held R1.3+ features remain held. B5.2/B5.3/B5.4/B6 retain their separate scope.

The next engineering batch is a **bounded B5.2 assignment** for route comparison, current-route identity, all-days planning, Places/save-only versus scheduling, selected-day picker and the ordinary one-save activity flow using the accepted B4 adapters. Its prerequisite B5.1 gate is satisfied. Prepare that concrete prompt/checklist before implementation; do not start B5.2 or reopen the approved design as part of this review.
