# R1.2-B5.4 — Integrated States, Journey Continuity and Presentation Polish

2026-12-16, Asia/Bangkok. **PREPARED FOR IMPLEMENTATION — CHATGPT SOL 6.1, EXTRA HIGH.** Use the owner's selected model/reasoning setting in the implementer chat; this document does not select it. Preparation changes English planning/status documents only. B5.4 implementation, independent acceptance and B6 have not started here.

## 1. Role, entry and accepted authority

Act as Lead Frontend Implementer for TravelPartner in `D:\Project\TravelPartner`. Deliver **R1.2-B5.4** through the actual production application, bounded integration fixes/polish, meaningful verification and an English handoff. Continue beyond audit/planning to resolve assigned integration defects. If the audit establishes that an area is already correct, retain it and prove the journey instead of making cosmetic churn. Finish **READY FOR INDEPENDENT REVIEW**, without self-acceptance or starting B6/R1.3.

Accepted prerequisite B5.3 is **`7c4686a258cd4e16ab764409f089b6b51ea2972c`**, remediation application/test source **`05c9f85a45de87fbc652d8f3a2069feaef565f19`**. **B53-F1/F2 are CLOSED, 36/36 bounded criteria PASS.** Fresh independent full Jest passed **29 suites / 320 tests**, including all **61 B5.3 cases**, plus the unchanged original booking correctness probe 1/1. Type/API/config/Hermes/docs/hygiene and exact-HEAD CI passed. Acceptance/status publication is **`b99cd140267c5f62e1ba17348ab597dafd5b554a`**; B5.4 assignment publication follows that documentation baseline. Inspect any newer commits before relying on this snapshot.

B5.1 remains accepted at `12ed703`, B51-F1/F2 closed; B5.2 at `5f69ff7` / source `550f031`, B52-F1/F2/F3 closed. Earlier accepted R1.1 `93fdc28`, JOB-01 `28be72d`, B0 `05c6435`, B1 `6e5eede`, B2 `bbbea016`, B3 `611f251`, B4 `9415688` and B4-F1–F8 remain intact. ADR-007 Candidate 1 is settled. The historical R1.1 checklist P3 already has its runbook closure label. No Foundation/JOB-01 rediscovery, retrospective re-review of closed findings or visual-concept selection is assigned.

Read in order:

1. This assignment and [B5.4 independent checklist](r1-2-b5-4-acceptance-checklist.md), [review register](review-register.md), [B5.3 final independent review](r1-2-b5-3-final-review-2026-12-16.md), its [checklist](r1-2-b5-3-acceptance-checklist.md), [remediation evidence](r1-2-b5-3-remediation-evidence.md) and [mapping](r1-2-b5-3-mapping.md). Preserve original failed/interrupted/rerun receipts.
2. [B5.1 final review](r1-2-b5-1-final-review-2026-12-15.md), [B5.2 final review](r1-2-b5-2-final-review-2026-12-16.md), their mappings/tests and the current [milestone plan](r1-2-execute-solo-implementation-plan.md).
3. [DUX-05 handoff](ux/dux-05-implementation-handoff.md)/[mapping](ux/dux-05-screen-mapping.json), [DUX-01 acceptance](ux/dux-01-acceptance.md), [DUX-02 foundations](ux/dux-02-foundations.md)/[tokens](ux/dux-02-tokens.json), [DUX-03 specification](ux/dux-03-screen-specs.md)/[state and release matrix](ux/dux-03-state-and-release-matrix.md), and especially [DUX-04 corrections](ux/dux-04-interaction-refinements.md).
4. Frozen [DUX-01 reference](ux/prototypes/dux-01-review.fragment.html), [DUX-03 reference](ux/prototypes/dux-03-review.fragment.html), their tracked styles/scripts and [brand sources](ux/brand/README.md). DUX-02's native system font and the final DUX-04 interactions override older prototype fonts/Preview/Apply wording. Synthetic prototype data is not product content.
5. [B4 runtime contract](r1-2-b4-mobile-runtime-contract.md), actual route wrappers, `AppRuntimeContextValue`, shared primitives/navigation/draft stores, normalized reads, accepted time/money/queue adapters and existing production journeys. Current source signatures supersede historical abbreviated method names. DUX mapping proposed paths are not an inventory of actual routes.

Check applicable ancestor/affected-directory AGENTS.md, status/index, actual HEAD and recent history before edits. At preparation only user `.vscode/` is untracked and the index is empty. Preserve user changes and `.vscode/settings.json`; ignored Vietnamese `docs/` and `.local/` must never be committed/pushed or copied wholesale into tracked artifacts. Engineering and product artifacts are English; preserve Unicode user/place content verbatim. Routine frontend decisions are yours within these contracts.

## 2. Exact outcome and boundaries

B5.4 completes **source/host integration of the accepted B5.1–B5.3 slice**. Audit all its real entry points and visible controls, resolve concrete cross-screen inconsistencies, and close the applicable state/interaction matrix. Preserve complete existing R1.1 route/cost/topology/structural/materialization/transit/wishlist and recovery functionality reached from the new presentation. A smaller prototype cannot replace a working editor.

Included:

- Continuity across Trips/create/Overview/details, route ideas/comparison/adoption, Plan/day/Places/picker/activity/tools, Today/execution, records/review, checklist/settings/lifecycle/boundaries/trash, Money/More/Sync Details and actual conflict routes.
- Adjacent existing Saved/Profile/auth/locked/session/deep-link transitions where needed to complete those journeys, preserving their current authority and capabilities.
- Loading/empty/unknown/error/invalid/busy/pending/conflict/bootstrap/protocol/locked/revoked/read-only/terminal states; actionable recovery and consistent task-specific Back/Cancel/return behavior.
- Bounded copy, form grouping, button hierarchy/state, focus/error semantics, safe areas and host reflow fixes using accepted shared primitives and design.
- Integration tests proving actual stored/queued/history/dependency outcomes, a coverage/defect matrix, English evidence and an honest B6 validation handoff.

Excluded: redesign/new palette/logo/layout; Foundation/JOB-01 discovery; backend/schema/domain/protocol/clock/security/native/dependency/SDK redesign; a second cache/queue/persistence authority; new provider services/maps or purchasing/cancellation/refunds; personal global collection authority; R1.3 expenses/Vault/reminder-delivery UI; collaboration/optimizer/community; native launcher/splash/dark-mode rollout; deployments and history rewrite. Do not turn the DUX S-depth/later-release matrix into permission to build every future feature. Preserve existing supported R1 functionality and accepted manual/unknown fallbacks.

Existing canonical limits remain explicit: booking.upsert has no separate booking-kind/participants/confirmation-state or new protected-composite creation fields; manual composites and existing protected-composite preservation are supported. Schedule-source Needs Review supports target/day/title/notes through its adapter. Do not invent missing wire fields or relabel unsupported enrichment as implemented. A genuine contract defect outside this batch is an identified dependency, not permission to bypass validation or silently declare a core criterion complete. Continue unaffected integration work and report the exact blocker.

## 3. Start with a concrete integration matrix

Create `engineering/r1-2-b5-4-integration-matrix.md` before dependent fixes. Inventory **actual** wrappers/components and visible actions, grouped by the families above. For each applicable task/state record:

- Entry/return route and bounded parameters; exact trip/plan/visit/day/transfer-side/DayTrip/item/operation identity.
- Real authorized read, preview and command owner; empty versus unavailable/bootstrap/error distinction.
- State, visible copy/action availability, draft lifetime, busy/repeat guard and recovery destination.
- Source/input/account/session invalidation and lock/revoke behavior.
- Checklist ID, existing versus new test, exact evidence and any defect/fix/dependency disposition.

Use a justified N/A only for a state that cannot lawfully occur in that task. No blanket “covered by B5.3” or checklist-only audit. Reuse valid existing tests explicitly and add the missing cross-family proof. Record each discovered defect's trigger, before/after behavior and proportionate regression. Already-correct areas need no forced code change. Historical assignments and manifests remain tied to their original source.

## 4. Frozen presentation and understandable actions

Keep **Monochrome Journeys revision 3**: original hierarchy/layout, charcoal/white, restrained Wayfold apricot, system sans-serif, rounded surfaces/pill actions and the existing floating labeled navigation. Use existing tokens/theme/primitives. No Warm/small-control revival, blanket restyling or new primary tab. One global or trip navigation bar at a time; large text retains complete words in the accepted adaptive layout.

Make the action hierarchy consistent within the current layout: one clear primary task action, distinct secondary/navigation and explicit destructive/local-cancellation actions, opaque named busy state, visible pressed/focus/unavailable/error states and >=48dp non-overlapping targets. Disabled actions explain the actual reason where needed. Back, Cancel, Reset, Keep draft and Discard remain distinct tasks; avoid extra confirmations or a separate Preview click for ordinary saves.

Review English copy through current i18n/shared-label conventions, including `src/i18n/en.ts` where appropriate. Use understandable names and consequences; no ordinary-screen hashes, tokens, fixture controls or implementation enums as primary copy. Preserve precise time/zone/source identity and actionable validation; clearer labels/help must not silently change an entered instant, guess a timezone or hide an exact interval. Do not expose private references/drafts through URLs, logs or errors. Unknown facts remain unknown, rather than zero or verified green.

Normal/large host comparisons must reference real production components and the frozen design source. Assert hierarchy, navigation/action roles, resolved style roles and field identity, not only the presence of labels/minHeight. Do not claim host trees are native screenshots, or build a substitute proof app/webpage to certify production integration.

## 5. Mandatory cross-family journeys

Use actual Expo Router wrappers + AppProviders + authorized SQLite/v3 data and coordinator where applicable. Fixtures may control I/O/time; they must not replace domain/queue effects with callback mocks. These journey groups may be separate deterministic tests, rather than one fragile monolithic test:

| ID | Required integrated result |
| --- | --- |
| J01 — Trip to chosen plan | Empty/one/many Trips; Create/Cancel/single-flight; Overview/current identity; zero/one/three-plus ideas, compare any two with explicit replacement; compare is zero-write; lawful adoption returns to the actual chosen plan without confusing anchor/comparison membership or changing immutable baseline accidentally |
| J02 — Saved place to exact day | Save as Must-go/Backup alone creates no visit; Plan's picker retains exact day/visit and categories plus Must-go; add/edit/cancel/Back/private duplicate continuations; repeated same-city visits, transfer sides and existing return-DayTrip scope stay distinct; saved priority, current visits and retained history agree across list/detail/Plan |
| J03 — Planned interval to Today and delay | Ordinary and booking FIXED_INSTANT duration/boundaries remain coherent with seconds; Today opens zero-write; status/pin/history are truthful; earlier saved/pending delay is the baseline; Shorten/Skip/Undo/Reset/Cancel/Back then one Save; multiple Red decisions; protect HARD/PINNED/DONE/unrelated work; Skip effects agree in Today/Plan/Places/Backup with no premature write |
| J04 — Disruption/transport/protected records | Closure/defer/exact Backup eligibility and unknown travel/hours; plan-versus-quote exact money; one lawful combined transport/ripple command; changing travel to a booking distinct from replacing its actual service; detachment retains booking/history/Needs Review; valid source-specific resolution and linked commitment/lodging/tour context remain consistent |
| J05 — Independent tasks/preferences | Checklist CRUD/status/DATE_ONLY and settings remain reachable and usable while a plan chain is conflicted; linked tasks never promote a booking; Yellow ranges/reset and non-dismissible Red/security truth remain; errors preserve typed data |
| J06 — Lifecycle and boundaries | Stored/effective state, unanchored Today, trusted 24-hour Start, explicit Complete/Cancel, terminal read-only/Archive/Restore and lawful Trash recovery; actual-start/boundary-zone/UTC-second/future-booking/parking decisions; no lifecycle write from navigation and no terminal reactivation |
| J07 — Queue and recovery | Three-plus real dependent/independent operations with no arbitrary cap; honest pending/conflict/barrier state; real 409 preserved intent/current-source refresh/renewed decisions; Keep draft zero-write; atomic reapply/or identified discard with dependent intent retained; verified 410 swap preserves pending/pre-images; 426 blocks unsupported writes; retry remains coordinator-owned; genuine ACK alone confirms |
| J08 — Source/session changes during work | Late A versus B route/input/source results cannot appear or enable Save; busy save versus navigation/lock/final awaited read; temporary lock hides protected content and preserves only lawful drafts; same-account reauth, received scope revoke, logout/account switch and purge cannot leak/recreate drafts; submitted generation cleared without deleting a newer one |

Retain all B51/B52/B53 and B1/B4/R1.1 assertions, especially coherent booking/ordinary/recovery intervals, current-versus-history place labels, originating Plan Cancel and the real B51 recovery settling guard. Do not reopen closed findings; new regressions must be corrected.

## 6. State, draft and authority requirements

Loading is not empty; failed/unauthorized/bootstrap-required reads cannot render invented empty data. Retain appropriate shell/context during loading, but hide protected content/navigation before lock/revoke render. Typed validation identifies fields and preserves unrelated values. Source changes invalidate stale decisions/preview generations and require renewal where consequential; do not reset the entire form during background refresh.

Each write uses existing accepted runtime/normalized/clock/domain preparation and atomic queue authority. Preserve final-await access/disposal/source checks, precise money/currency/FX provenance, whole UTC interval/DST/TZDB rules and actual effective lifecycle. No screen SQL/direct API/cache writes, optimistic-effect construction, self-authored replacement IDs or competing retry loop. Narrow frontend binding/exposure fixes may use existing guarded adapters without changing contract semantics; demonstrate any affected transaction/source parity.

Busy is synchronous single-flight and blocks competing actions consistently. Transaction failure retains the draft and rolls back queue/pre-image effects. A successful local save is Saved on this device / Waiting to sync, never Synced before ACK. Intentional task cancellation versus Back versus temporary lock follows the already accepted semantics: ordinary activity Back may retain its draft; delay Cancel/Back/deliberate leave clears only its unsaved proposal, Reset stays, temporary lock preserves lawful draft. Preserve older saved/pending work, exact context and return position.

Terminal/read-only/unknown/unavailable controls show a truthful reason and lawful next step, not an inert button or raw exception. Global Saved continues its actual trip-selection/Places fallback; do not fabricate a personal collection. Account/session/device routes retain existing security and unsent-work warnings. No sensitive draft/reference/credential/provider content in diagnostics or route params.

## 7. Layout, accessibility semantics and verification

Complete the applicable family/state host matrix at **360/407dp × font scale 1/1.45/2**. Include long Unicode titles/place names, long action/error labels, large exact money, long lists, invalid/busy/terminal states and live reflow while typing. Keep stable semantic component/field identity, uncapped font scaling, no fixed lineHeight/clipping/split navigation words, safe-area/scroll/keyboard semantics and >=48dp targets. Verify non-color-only state/severity and label/error/action accessibility associations. Source/host semantics are required here; physical raster/IME/focus restoration/TalkBack/usability certification remains B6. Do not request a phone or install another proof APK to finish B5.4.

Add meaningful tests for discovered defects and uncovered journey boundaries; do not duplicate every accepted low-level test or mirror implementation. Run the locked mobile commands from `apps/mobile` on the final source/test tree:

```text
node node_modules/typescript/bin/tsc --noEmit
node scripts/generate-api-types.mjs --check
node node_modules/jest/bin/jest.js --watchAll=false --runInBand
node node_modules/expo/bin/cli config --json
node scripts/check-android-bundle.mjs
```

From root run operational-handoff document tests, repository hygiene and whitespace checks. The accepted starting suite is 29 suites / 320 tests, not a fixed future count. Use the required approved local Python/SQLite subprocess access; the last reviewer restricted-sandbox full attempt stalled in an old parity child, was preserved as interrupted, and the unchanged unrestricted run passed. Record actual environment/results; do not classify a stalled/interrupted run as PASS.

Keep React act/warning guards and behavior assertions. The prior R1.1/TripDetail timing observations must not be hidden with sleeps, arbitrary timeout inflation, warnings suppression or deleting assertions. Where a test observation is actually premature, await the real read/idle/settled state and preserve its original behavior checks. Record every failed/interrupted/isolated/rerun outcome; an isolated pass does not prove a full pass. Repeat or broaden checks only when changes/failures justify it. Reuse unchanged backend/native evidence explicitly, and verify any reported CI against the exact final HEAD.

## 8. Deliverables, publication and stopping point

Deliver:

1. The integration matrix with all assigned families/applicable states, actual route/action/data/draft ownership, defect dispositions and J01–J08/checklist/test references.
2. Bounded production fixes/polish and meaningful production-wrapper/SQLite/coordinator regression coverage. If no fix is needed in an area, give concrete retained-source/test proof.
3. `engineering/r1-2-b5-4-evidence.md`: exact base/ordered own commits/source/HEAD, changes and before/after, frozen design comparison, row-to-source/test results, operation counts/store/history/dependency/zero-write/security/time/money observations, commands/cwd/counts/failures, CI provenance, preserved files, genuine blockers and source/host versus deferred evidence.
4. A new B5.4 source manifest for changed source/tests, bound to the tested source commit with LF-normalized hashes. Do not rewrite old manifests or claim receipts for untested final bytes.
5. `engineering/r1-2-b6-validation-handoff.md`: precise production routes/build/run prerequisites using existing tooling, deterministic non-PII scenario references, and **unexecuted B6 gates** for physical Android/offline Today SLA, lifecycle/worker convergence/soak, force-stop/reboot/clock re-anchoring, security/leak checks, font/IME/TalkBack/focus and representative-user follow-up. Distinguish host evidence/reused prior receipts from actual future device/backend/PostgreSQL results. This is preparation, not B6 execution/sign-off.

All links must work in a clean checkout. Keep the independent checklist/status decisions with the Architect/Reviewer; supply coverage rather than self-accepting or changing historical accepted findings. Routine frontend implementation choices do not need another concept approval.

The owner's standing instruction authorizes **focused commits and normal push to existing `origin/main` after verified work**. Use existing repo-local identity and English Conventional Commits (subject <=72 characters), explicit owned staging and inspected cached diffs; preserve actual check timestamps independently of commit metadata. Preserve `.vscode/`, user/unrelated changes and ignored `docs/`/`.local/`. No blanket staging, force-add, force-push, history rewrite, deployment or fabricated receipts. If a real permission/environment restriction prevents a step, complete independent work and report the exact blocked action honestly.

Finish **READY FOR INDEPENDENT REVIEW — R1.2-B5.4**, with exact base/source/HEAD/own commits, push outcome, tests/failed-run history, coverage and remaining dependencies. Do not declare B5/R1.2 accepted, execute B6, expand held features or redesign the approved interface. The original Architect/Reviewer chat makes the independent decision on the submitted commits.
