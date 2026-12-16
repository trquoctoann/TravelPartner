# R1.2-B5.2 implementation evidence

> **Current independent disposition — 2026-12-16: ACCEPTED LOCALLY at `5f69ff731802d342c49a58e12bc534d3c3b361cd`** (remediation application/test source `550f031`). B52-F1/F2/F3 are CLOSED; all 24 [checklist](r1-2-b5-2-acceptance-checklist.md) rows PASS within source/host/CI scope. The [final independent review](r1-2-b5-2-final-review-2026-12-16.md) supersedes the earlier decision, preserving original failed/rerun evidence below. B5.3 prompt/checklist is next; B5.4/B6 and held/platform gates remain separate.

> **Historical initial independent disposition — 2026-12-16: CHANGES REQUESTED through `212c420` (source `cdc3c2c`).** P2 B52-F1/F2 and nonblocking P3 B52-F3 are recorded in the [independent review](r1-2-b5-2-review-2026-12-16.md); the [checklist](r1-2-b5-2-acceptance-checklist.md) has 5 UNMET / 19 PENDING. B5.1 remains accepted; B5.3 stays gated. The READY status, local/untracked-file descriptions and producer receipts below describe the original submission checkpoint. The [review register](review-register.md) records the subsequent English-document publication decision.

> **Historical remediation handoff — 2026-12-16:** F1/F2/F3 corrections and new production-route/store regressions are submitted in the [remediation evidence](r1-2-b5-2-remediation-evidence.md), with a separate source manifest. The independent decision and checklist dispositions above remain unchanged pending re-review. Original receipts below remain historical.

2026-12-16, Asia/Bangkok. **READY FOR INDEPENDENT REVIEW — R1.2-B5.2.** Implementation handoff only; the Architect/Reviewer owns acceptance. The independent checklist remains unchanged and PENDING. B5.1 and earlier acceptances, B51-F1/F2 closure, historical R1.1 P3 and platform deferrals remain intact.

Accepted base: `12ed703431ad7519fffc43b3785cc115dd5410e3`, branch `main`. Verified implementation source commit: **`cdc3c2c878ebd31334767488dc8e17d1909c5e2f`** (`feat(mobile): implement R1.2-B5.2 planning and places flows`). This report and the manifest follow in a focused evidence commit; the final repository HEAD is that subsequent commit. The owner explicitly instructed on 2026-12-16 to always commit and push after completing work. That standing instruction authorizes these focused commits and a normal push to `origin/main`. Earlier verification was performed against the same source bytes before committing. No deployment or independent acceptance is implied. [Mapping](r1-2-b5-2-mapping.md) was created before dependent application code; its final route inventory includes the retained planning tools. [Source manifest](r1-2-b5-2-source-manifest.json) identifies the 27 submitted mobile route/source/test files.

Local assignment inputs were `engineering/r1-2-b5-2-implementation-prompt.md`, `engineering/r1-2-b5-2-acceptance-checklist.md`, and `engineering/r1-2-b5-1-final-review-2026-12-15.md`. They remain local reviewer records, not implementation artifacts swept into a commit. No applicable ancestor/repository AGENTS.md was found. Entry status, index, recent history and differences from the accepted base were inspected. The nine pre-existing modified engineering/UX document diffs compare equal to the entry receipt when decoded as UTF-8; existing untracked reviewer records, `.vscode/`, ignored `docs/` and other `.local/` contents were preserved. No file under `docs/` or `.local/` is tracked.

## Submitted behavior and ownership

- Route ideas and comparison retain N independently stored ideas, actual chosen-plan identity, a two-member pair, explicit third-selection slot replacement, saved pair/list position, aligned metrics and factual duration differences. Incomplete totals are labeled unknown or known subtotals. Anchor never substitutes for Current route. Confirmation shows consequences inline and uses the existing command; an in-transaction candidate/plan basis guard prevents confirming obsolete consequences. Full candidate, topology, cost, transit, structure, materialization, refinalization and recovery continuations remain reachable.
- The production Plan wrapper now opens DayPlanScreen. It reads normalized B4 schedule overlays, groups all days by exact visit, distinguishes transfer sides and exact DayTrip contexts, retains selected day/scroll, and exposes existing TripPlanScreen through `plan/tools`. Exploring/terminal plans are read-only. Legacy embedded schedule arrays do not populate the new timeline; a test explicitly supplies an embedded ghost record and proves its absence.
- Trip Places provides Discover cached/private sources and Saved for this trip, city/visit and category browsing, an independent Must-go filter, genuine facts/unknowns and a neutral image placeholder. Existing provider search, private creation, 100m/name duplicate policy, hours overrides and saved-place management remain connected. Saving Must-go/Backup changes intent only. Scheduled visits are computed separately from normalized records.
- Plan → Add a place opens the selected-day picker and then time form directly. Places → Schedule a visit first presents eligible exact contexts, including explicit return-day-trip identities. Ordinary place/free-rest creation, editing, pinning and removal use B4 adapters. Flexible removal returns intent to Backup atomically without deleting the place. No execution-status or booking action is added.
- Read-only create/update preview methods share the existing B4 preparation functions with the atomic writes. Preview, read, filter, navigation and Cancel create no operation. Save rechecks the exact source key in the transaction. Delete/pin compare the viewed item there. These guards stay outside wire payloads; canonical commands, enums, fingerprints, money and queue ownership are retained.
- Drafts use existing account-scoped RAM storage. Context changes have semantic identity keys, never width/font keys. Live reflow preserves input identity. Temporary lock hides content and retains the lawful draft; logout/account switch purge it. Received scope revocation removes the visible trip and its RAM planning intent before awaited key erasure. Transactional queue scope checks reject a late operation on a revoked/locked scope.

## Checklist evidence index

These are implementation evidence pointers, **not independent PASS dispositions**. Production route tests use ExpoRoot, actual route wrappers, AppProviders and on-disk SQLite. I/O/timing mocks do not replace queue/store assertions.

| Criterion | Source and evidence |
| --- | --- |
| B52-ENTRY-01 | Entry audit and preservation receipt above; manifest contains only bounded mobile work. No backend/schema/protocol/dependency/native configuration changes. |
| B52-MAP-01 | [Mapping](r1-2-b5-2-mapping.md); `plan/tools` and `wishlist/manage` retain the original complete screens; existing candidate/transit/structure/conflict routes remain registered. |
| B52-DESIGN-01 | B5.1 tokens/primitives/navigation reused; frozen-source comparison below; six production surfaces × six live width/font settings in [journeys](../apps/mobile/tests/r1_2.b5_2.journeys.test.tsx). |
| B52-COMPARE-01 | [RoutePairPicker](../apps/mobile/src/features/explore/RoutePairPicker.tsx), [RouteCompareScreen](../apps/mobile/src/features/explore/screens/RouteCompareScreen.tsx); real three-idea replacement/Back/zero-write journey. |
| B52-CHOSEN-01 | [ExploreRoutesScreen](../apps/mobile/src/features/explore/screens/ExploreRoutesScreen.tsx) and comparison use actual `source_candidate_route_id`; journey selects a different pair and proves chosen identity/store plan unchanged. Accepted Overview identity code is retained. |
| B52-ADOPT-01 | Inline consequences, existing refinalization decisions and command in RouteCompareScreen; real adoption/store proof plus transactionally rejected obsolete candidate basis. Existing R1.1 adoption/impact regressions retained. |
| B52-DAYS-01 | [DayPlanScreen](../apps/mobile/src/features/plan/screens/DayPlanScreen.tsx), [planningContext](../apps/mobile/src/features/plan/planningContext.tsx); grouped exact visits, bounded days, repeated city/transfer journey and 90-day/30-visit case. |
| B52-PLAN-01 | `usePlanningData` reads `loadTripScheduleItems`, preserves availability/errors/cached rendering; timeline includes deferred/time-not-set and protected/history records. Exploring/terminal writes unavailable; bootstrap-required state does not fabricate an empty normalized schedule. |
| B52-PLACES-01 | [TripPlacesScreen](../apps/mobile/src/features/places/screens/TripPlacesScreen.tsx), retained AddPlaceScreen and wishlist management. Local/private/cache/provider availability is explicit; no route-ideas shortcut or global collection authority. |
| B52-SAVE-01 | Place detail save-only journey asserts exactly `wishlist.upsert` and zero schedule rows; independently displayed saved intent and actual scheduled visits. |
| B52-PICKER-01 | Actual Plan/picker/form and Places/detail/context/form journeys; exact source/visit/day/side/DayTrip parameters and RAM return day; no free text in route parameters. |
| B52-ACTIVITY-01 | [ScheduleActivityScreen](../apps/mobile/src/features/plan/screens/ScheduleActivityScreen.tsx), shared preparation in [offlineExecution](../apps/mobile/src/platform/sync/offlineExecution.ts), typed [runtime](../apps/mobile/src/bootstrap/providers.tsx); rapid presses yield one real operation/item; place/rest/edit/remove/pin effects verified. |
| B52-IMPACT-01 | Red/unavailable/stale results keep input, invalidate the prior review and permit an explicit new interval review. No automatic Needs-review override. Protected booking, structure, new DayTrip and recovery work retain existing dedicated flows. Exact cutoff failure and stale atomic-save rejection tested; B1/B4 conflict suites retained. |
| B52-IDENTITY-01 | Latest local duplicate read, pending private identity dependency and explicit reuse journey; exact DayTrip success and wrong-day/leg rejection; atomic Backup removal and surviving place proof. |
| B52-TIME-01 | B4 temporal preparation reused; exact `09:10:37` relative/null-UTC store assertion and dated gap choice with actual UTC/offset/TZDB save. Dated local date remains tied to selected day; absent timezone requires actual IANA input. Existing B1/B4 fixed-instant/fold/whole-interval tests retained. |
| B52-MONEY-01 | [comparisonPresentation](../apps/mobile/src/features/explore/comparisonPresentation.ts) uses accepted BigInt formatting/rollups; `900719925474099301 JPY` remains exact in real comparison. Unknown/completeness and original-budget consequences remain distinct. Money/domain regressions retained. |
| B52-ASYNC-01 | Account/session/trip-scoped reads, input generation keys and transactional source keys; delayed real validation cannot overwrite newer input; actual operation contains latest `11:59:59`. Route source drift rejection also verified. |
| B52-SEC-01 | Existing ProtectedRouteGate plus trip-unavailable guards and scoped draft cleanup; real persisted lock/reauth/logout/account switch and real coordinator entitlement-revocation journeys. No credentials/notes/drafts in route or error metadata. |
| B52-SYNC-01 | Quiet footer uses actual scope-aggregated VisibleTripView state from the coordinator; pending local save appears in the real journey. No new queue/cache/recovery editor; old B4 v1/v2/v3 dependencies, conflicts and erase behavior retained. |
| B52-FORM-01 | Stable fields and account RAM drafts across live reflow/lock; validation failures retain time/context; deliberate Cancel is zero-write. Semantic route keys change only for a different trip/place/item/context. |
| B52-LAYOUT-01 | Production hierarchy/control assertions for comparison, Plan, Places, detail, picker and activity at 360/407dp × 1/1.45/2; scalable text, no fixed line-height/line cap, >=48dp host min-height, safe inset/keyboard scroll contract and one trip bar. Existing focus/pressed/busy/error primitive tests retained. |
| B52-JOURNEY-01 | New 20-case production-router/runtime/real-SQLite suite and retained R1.1/B4/B5.1 suites. Queue and normalized row assertions accompany mutation journeys. |
| B52-REG-01 | Fresh checks and honest failed/interrupted run history below. No old acceptance or isolated result is substituted for full-suite evidence. |
| B52-HAND-01 | English mapping, this evidence and source manifest; entry preservation, doc tests, hygiene, links and whitespace verification. Independent checklist untouched; later gates remain open. |

## Frozen presentation comparison and evidence boundary

Compared actual production source and host-rendered ordering with [DUX-01 journeys](ux/prototypes/dux-01-journeys.js), [DUX-03 core](ux/prototypes/dux-03-core.js), [DUX-02](ux/dux-02-foundations.md) and [DUX-04 corrections](ux/dux-04-interaction-refinements.md). Prototype itinerary, photography and provider facts are not imported.

| Production state | Normal layout / large-text adaptation checked |
| --- | --- |
| Ideas/comparison, three ideas, current second idea, pair 3 + 2 | Idea identity and comparison membership separate; explicit slot replacement; metrics aligned by common row, paired at normal size and stacked at large text; consequence summary beside real route action. No first/anchor chosen fallback. |
| Empty Plan, Day 2 transfer origin, repeated Tokyo visits | Heading → day navigation/all days → visit/zone/transfer context → timeline/empty day → Add → retained planning tools → quiet sync → trip bar. Host assertions check increasing order. |
| Places and selected-day picker | Real sources/city context → collection/query/categories/Must-go → place rows → search/private continuation → quiet sync/navigation. Picker retains exact day and opens time directly. |
| Place detail, saved and unscheduled | Neutral cover → real facts/unknowns → independent intent/schedule state → save-only actions → separate scheduling/context selection → quiet sync/navigation. Host ordering asserted. |
| Ordinary activity and dated gap | Selected identity/day → stable labeled fields → inline current evaluation/unknown warnings → one ordinary save; error/busy states retain draft. Same form reflows without adaptive remount. |

These are production **source/host** checks, not physical raster/touch/IME/TalkBack or participant evidence. Hermes/config prove bundling/configuration, not native compilation or phone behavior. No new native compile, physical device, security/clock drill or participant study is claimed.

The existing DayTrip wire provides exact mother visit, scheduled day and return cutoff. It does not provide separate outbound departure/round-trip allowance fields. B5.2 preserves and validates that actual cutoff, blocks a missing cutoff in the ordinary form, keeps unprovided travel explicitly unverified, and connects existing structural setup. No unprovided travel duration/departure or new persistence contract is invented. Full booking/tour/lodging/transport/structural editors retain their existing scope and guards.

## Fresh verification

All mobile commands run in `D:\Project\TravelPartner\apps\mobile`; repository commands run in `D:\Project\TravelPartner`.

| Command | Fresh result |
| --- | --- |
| `node node_modules/typescript/bin/tsc --noEmit` | PASS on final mobile source. |
| `node scripts/generate-api-types.mjs --check` | PASS; generated OpenAPI types up to date. |
| `node node_modules/jest/bin/jest.js --watchAll=false --runInBand` | **PASS, 28 suites / 250 tests, 119.874s**, final source. Required approved local Python/SQLite child-process access outside the sandbox. No React act warning. |
| `node node_modules/expo/bin/cli config --json` | PASS; telemetry disabled for that process. |
| `node scripts/check-android-bundle.mjs` | PASS; fresh Hermes `entry-478914f9ec2c8d410e63424cf258a917.hbc`, **5,405,533 bytes**. |
| `backend/.venv/Scripts/python.exe -m pytest backend/tests/unit/test_operational_handoff.py -q` | PASS, **3 tests**, 0.72s initially; handoff rerun 0.59s; commit-authorization document rerun **3 passed**, 0.51s. |
| `backend/.venv/Scripts/python.exe backend/scripts/check_repo_hygiene.py` | PASS. |
| `git diff --check` | PASS; existing LF/CRLF conversion notices are retained and are not whitespace errors. |
| Handoff/source checks | PASS: local Markdown targets exist; LF-normalized SHA-256 manifest matches the submitted mobile files; no production file is newer than the Hermes receipt; original document diffs unchanged, index empty and ignored material untracked. |

CI results for these B5.2 commits have not been inspected. The fresh local verification above matches the implementation commit. Earlier CI/native/backend evidence is historical acceptance context only and is not relabeled fresh B5.2 evidence.

## Failed, diagnostic and rerun history

Ignored receipts are under `.local/b52/`; this document carries portable command/count/provenance summaries. They are not committed/pushed evidence attachments.

| Receipt / phase | Result and correction |
| --- | --- |
| Initial type/refactor attempts | The first refactor script was invoked from mobile instead of root and did not run; corrected cwd. Early type failures covered wrapper generic constraints, possibly undefined pair members, test fixture method names and the noncanonical test command `route.update`; all corrected to current typed contracts. No compiler check was weakened. |
| `targeted-initial.log` | **2 failed / 29 passed**, 3 suites: old navigation empty-state identifiers and an unsettled old route-editor race test. Equivalent empty-state identifiers restored; subsequent old R1.1 suite passed. |
| `journeys-initial.log` | **5 failed / 1 passed**: fixture method names, ambiguous text query, root rerender replacing its provider, and unfinished async assertions. Corrected fixtures and actual live dimension subscription. |
| `journeys-rerun-1.log`, `-2.log` | Each **1 failed / 5 passed**: first the root remount harness, then a returned day screen not yet loaded. Added actual loaded/busy settling, preserving assertions. |
| `journeys-rerun-3.log` | **2 failed / 7 passed**: private duplicate submitted before identity read completed, plus a day-load act warning. Submission now rereads authorized identities; async store observations use awaited act. |
| `journeys-rerun-4.log`, `-5.log` | **9/9**, then expanded **12/12** passed; intermediate scope, not final full suite. |
| `targeted-rerun-1.log` | **2 failed / 41 passed**, 4 suites: accepted B5.1 navigation needed a final day-loaded assertion; new adoption fixture lacked mandatory day-budget contexts. Both corrected without removing behavior checks. |
| `journeys-rerun-6.log`, `-7.log` | Each **2 failed / 13 passed** with overlapping act scopes after mounting several router roots in one matrix case. Same six surfaces now have independent parameterized cases and lifecycle cleanup. |
| `time-security-isolated.log` | **2 passed / 13 skipped** diagnostic isolation only. Not a full-suite pass. |
| `journeys-rerun-8.log` | Expanded **20/20 passed**, 52.76s, before final source formatting/interval retry control. |
| `full-1.log`, `full-2.log`, `full-diagnostic.log`, `transit-isolated.log` | Sandboxed runs were interrupted while the unchanged Python transit parity runner blocked. They produced no full result and are **inconclusive, not passes**. A read-only progress reporter and temporary line tracing located the child-process seam; all temporary tracked-test tracing was restored byte-for-byte. |
| `transit-outside-sandbox.log` | With approved local child-process access, unchanged regression **1 passed / 22 skipped**, 4.829s. Established the sandbox-related blocker; no backend/test assertion fix was made. |
| `full-final.log` | Exact required standalone command, final source, approved child-process access: **28/28 suites, 250/250 tests, 119.874s**, no React act warning. B1/B4/R1.1/B5.1 assertions all retained. |
| Entry preservation probe | First assertion used implicit Windows text decoding; explicit UTF-8 comparison proved the nine original diffs identical. No reviewer/UX/user file was changed by this task. |

Node's existing `punycode` deprecation is preserved in test receipts. No warnings or regression assertions were suppressed. The final standalone result below must govern, rather than these intermediate results.

## Remaining gates

B5.3 execution/recovery/booking/lifecycle editors, B5.4 integrated polish/acceptance and B6 physical native/security/clock/accessibility/participant certification remain open. Global collection persistence, R1.3 expenses/refunds/Vault/reminders, collaboration/optimizer/community/provider purchasing, map/SDK upgrades, native dark-mode/launcher rollout and deployment remain held. Independent acceptance remains in the original Architect/Reviewer chat.

## Commit and push authorization addendum

The owner's standing instruction is to commit and push after completed work. For this submission, the implementation commit contains exactly the 27 manifest-listed mobile source/test/route files plus the B5.2 mapping. Its index was checked against that explicit path set and all indexed source hashes matched the tested manifest. This evidence commit contains only this report and the source manifest. Existing reviewer/UX/user documents, prepared assignments/checklists, `.vscode/`, ignored Vietnamese working material and `.local/` receipts are excluded. The authorized push target is `origin/main`; final push receipt and exact final HEAD are reported in the chat. No history rewrite or force push is authorized or used.

## Independent Review Addendum — 2026-12-16

The reviewer inspected exactly `12ed703..212c420` and independently matched all 27 mobile files to the LF-normalized source manifest. Fresh full standalone Jest passes **28/28 suites, 250/250 tests, 128.092s**, without a React act warning. TypeScript/API drift, Expo config, fresh Hermes (`entry-478914f9ec2c8d410e63424cf258a917.hbc`, **5,405,444 bytes**), 3 handoff tests and repository hygiene pass. The Hermes size is the reviewer's own receipt, distinct from the producer receipt above. Public GitHub API results verify Mobile run `49693974126`, guard `49693974195` and Backend CI Harness `49693974147` completed/success on exact push-event HEAD `212c420d12287796e546d67fa29276ac751a5e1b`; the evidence commit is that event's HEAD, containing the submitted source tree.

Independent production-route/AppProviders/real-SQLite observation probes completed three scenarios. Correctness assertions then **fail 3/3**, 5.865s: entered FIXED_INSTANT duration 30 stores 60; SKIPPED/UNSCHEDULED history is labeled Scheduled; Plan-entry Cancel returns to the picker. The initial observations are not correctness passes and the full submitted-suite pass does not cover these missing cases. The independent report defines bounded fixes and evidence requirements; no source fix was applied by the reviewer. Historical producer failures/reruns and the actual host/native/participant boundaries above remain intact.

## Final Independent Acceptance — 2026-12-16

The reviewer inspected exactly `cc44265..5f69ff7` and independently verified the nine-file remediation manifest. Application/test source `550f031` resolves F1/F2/F3 without domain/runtime/queue/store changes. The exact original intended-result probes pass **3/3, 32.418s**: duration 30 stores 30 with a coherent end, skipped/unscheduled history is not Scheduled, and Plan-origin Cancel returns to the exact day with zero queue operations. Fresh full standalone Jest passes **28/28 suites, 259/259 tests, 129.883s**; type/API/config, fresh Hermes (`entry-6fbcd59d017fc9056e3a333efb8e1a3c.hbc`, **5,409,008 reviewer bytes**), handoff/hygiene/whitespace/link checks pass. Exact-source CI on `5f69ff7` is independently verified successful: Mobile `49699463816`, guard `49699463828`, Backend CI Harness `49699463932`.

B5.2 is **ACCEPTED LOCALLY at `5f69ff7`**, 24/24 bounded criteria PASS. Producer receipts and the original 250-test pass/three failing independent probes remain historical rather than being rewritten. No new finding, application fix or later-slice implementation is introduced by the final review. Physical-native/IME/focus/security/clock/SLA and participant evidence remain B6. See the final report for precise source/host/CI/reused evidence boundaries.
