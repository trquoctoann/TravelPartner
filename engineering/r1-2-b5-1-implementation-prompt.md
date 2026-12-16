# R1.2-B5.1 — Approved Design Integration: First Native Presentation Slice

> **Historical assignment snapshot — status indexed 2026-12-16:** B5.1 accepted locally at `12ed703`; final review `r1-2-b5-1-final-review-2026-12-15.md`. Original preparation/delivery wording below is retained as history. Use the [review register](review-register.md) and current milestone plan for present decisions; this completed assignment does not open a new batch.

2026-12-15, Asia/Bangkok. **READY TO SEND TO GEMINI.** The owner requested implementation of B5.1 using the approved design. This is the concrete assignment for that first slice; this document does not claim it has been dispatched, implemented or accepted. The Architect/Reviewer retains independent acceptance authority. Preparation changes no application code and performs no commit/push.

## 1. Assignment and entry baseline

Act as Lead Frontend Implementer for TravelPartner in `D:\Project\TravelPartner`. Implement **only R1.2-B5.1**, the first presentation slice of the existing B5 batch. Follow this assignment and its [acceptance checklist](r1-2-b5-1-acceptance-checklist.md). Finish READY FOR INDEPENDENT REVIEW; do not self-accept or proceed to B5.2–B5.4/B6.

Accepted engineering prerequisites:

| Prerequisite | Accepted baseline |
| --- | --- |
| B1 | `6e5eede` |
| B2 | `bbbea016` (production source `2cd7fda`, B2-F1–F7 closed) |
| B3 | `611f2514b67c086d1b8388cfd72c8b44923cd0af` (production source `5f901ba`, B3-F1–F5 closed) |
| B4 / assignment baseline | **`941568808b18fafedc2821b38189eaa93aeaadbc`**, production `2685eb7`, final tests `1f44442`; B4-F1–F8 closed, 28/28 criteria accepted locally |

Read applicable AGENTS.md, Git status and recent history before editing. Inspect every change after the assignment baseline before relying on this snapshot. Preserve entry user/reviewer/UX changes, `.vscode/`, ignored `docs/` and `.local/`. Do not restart Foundation/JOB-01 or reopen earlier acceptances/platform deferrals.

Read in order:

1. This prompt, its checklist, [milestone plan](r1-2-execute-solo-implementation-plan.md), local `engineering/r1-2-b4-final-review-2026-12-15.md` and [B4 runtime contract](r1-2-b4-mobile-runtime-contract.md). Consult local `engineering/r1-2-b2-final-review-2026-12-14.md` and `engineering/r1-2-b3-final-review-2026-12-15.md` for accepted server/domain boundaries. These reviewer records exist locally but are not assumed committed.
2. [DUX-05 handoff](ux/dux-05-implementation-handoff.md) and [screen/action mapping](ux/dux-05-screen-mapping.json), then [DUX-01 acceptance](ux/dux-01-acceptance.md), [DUX-02 foundations](ux/dux-02-foundations.md), [resolved tokens](ux/dux-02-tokens.json), [DUX-03 screen details](ux/dux-03-screen-specs.md), [release matrix](ux/dux-03-state-and-release-matrix.md), [DUX-04 corrections](ux/dux-04-interaction-refinements.md) and [brand sources](ux/brand/README.md).
3. Inspect the accepted [DUX-01 visual reference](ux/prototypes/dux-01-review.fragment.html) and [detailed interaction reference](ux/prototypes/dux-03-review.fragment.html). Later DUX-04 corrections override older interaction wording; the DUX-02 native system-font decision overrides the frozen web font. Use repository artifacts, not a transient conversation-preview state, as authority.
4. Inspect current app routes/screens, shared primitives, runtime types, B4 read models and their tests before composing UI.

The 2026-12-14 DUX-05 mapping/handoff/template describe their historical source snapshot. Statements there that B2 is in progress or B4 adapters do not exist are superseded by the accepted baselines above. The frozen design and held-feature boundaries remain authoritative. This assignment replaces the older first-slice template for execution, not the approved design.

## 2. Exact outcome and scope

Deliver the first real native application presentation of **Monochrome Journeys revision 3**: the shared visual foundation, Trips/create/Overview and working navigation continuations. These must use existing authorized local data and survive offline/lock/recovery, rather than reproduce a synthetic itinerary.

| In B5.1 | Boundary |
| --- | --- |
| Shared tokens/theme and scalable primitives | One semantic migration with auth/lock/error/legacy consumer regression; no second theme or font stack |
| Trips and creation | Restyle existing real list/form; creation opens the new trip Overview; preserve supported fields and local-first semantics |
| Overview | Real chosen-route identity, trip facts, budget/review summary and phase-appropriate navigation; metadata editing remains reachable separately |
| Navigation | Global Trips/Saved/Profile and trip Overview/Plan/Places/Money/More; one bar at a time, valid back/deep-link/context behavior |
| Today continuation | Read-only B4 timeline/effective state for the Active CTA; no execution/lifecycle controls in this slice |
| Money continuation | Read-only actual baseline/forecast/completeness; no expenses/refunds UI |
| More/Profile/sync details | Available real functions/account/session routes and truthful sync details; no fabricated preferences or recovery actions |

Keep the existing Explore/editor/compare, Plan/structural/materialization/transit and Wishlist/private-place routes fully usable. Their detailed redesign and new ordinary activity/picker flow belong to B5.2. Delay/disruption/transport actions, booking/lodging/checklist/lifecycle editors and new v3 conflict-resolution editors belong to B5.3. Full integrated B5 acceptance is B5.4. Existing current-release functionality must remain reachable while its presentation awaits a later slice.

Excluded: new concept/logo exploration; Warm Journeys or the rejected small-control experiment; backend/schema/domain/worker changes; another cache/queue/clock; protocol reactivation/redesign; provider/maps/SDK/dependency upgrades; global collection persistence; native dark-mode/launcher/splash rollout; R1.3 expenses/refunds/Vault/reminder delivery; collaboration/optimizer/community; cloud deployment and B6 device certification.

## 3. Frozen visual and component contract

Retain the approved normal-screen hierarchy, section order, rounded cards, restrained imagery, pill actions and floating labeled navigation. Adapt for native content, safe areas and large text; do not turn it into a new dashboard or a different layout. English product copy and engineering artifacts; preserve Unicode user/place data.

Use the single `apps/mobile/src/shared/ui/tokens.ts` -> `theme.ts` seam and accepted DUX-02 semantic roles: white `#FFFFFF`, muted `#F5F5F3`, primary text `#202120`, secondary/essential boundaries `#6E706E`, charcoal CTA `#282A28` with white text. Decorative `line` cannot identify an essential control. Warning body text is ink on `#FFF0E2`; `#B95209` is its semantic icon/detail. Preserve readable error/information/success meanings where used by existing screens.

Wayfold apricot `#FB9441` is a restrained brand facet, not the primary CTA or a general selection/success color. Use canonical Wayfold artwork with live accessible TravelPartner wordmark text. A bounded header raster export/copy from the canonical source into application assets is allowed with provenance; no redrawing, runtime SVG/font dependency or native icon/config change. Production must not import engineering prototypes, proof components or test fixtures. Use a neutral cover when no authorized real trip image exists. No prototype photography or synthetic Japan data in customer screens.

Keep Android/system sans-serif through `ScalableText`, font scaling to 2, adaptive metrics and no fixed native line height. Reference geometry from DUX-02 is content padding/card radius 22, field radius 14, primary minimum 52 and field 50; these are content-driven targets, not fixed container heights. Preserve meaningful human words at large text. Use >=48dp non-overlapping actionable bounds, not visually enlarged icons everywhere.

Adapt existing `ScalablePrimitives.tsx`/`fontLayout.ts` centrally: opaque named busy actions, synchronous repeat guards, distinct unavailable reason/recovery, neutral pressed state, visible pinned-stack hardware focus, labeled fields and associated errors. Do not nest competing Pressables. Keep stable field/component identity and account-scoped screen state through live font/width changes; an adaptive layout-key remount must not erase typed input, dirty-field revisions, caret intent or navigation context. Preserve existing stale-submit/dirty-field behavior in metadata editing.

Audit every shared consumer, including sign-in/up/reset, temporary lock, account sessions, legacy Plan/Explore and recovery screens. Light is the complete target; the bounded dark component study does not authorize full-screen native dark mode. Do not cap font scaling or weaken existing layout/security checks to accommodate the theme.

## 4. Routes and navigation continuations

Preserve existing route URLs and safe `tripId`/`operationId` parameters. Use thin Expo Router wrappers -> feature screens -> typed runtime. Proposed route wrappers may be added for `trips/[tripId]/details`, `/today`, `/money`, `/more` and `/more/sync` as needed by the DUX-05 mapping. Document exact added routes; their absence at entry is not a missing backend contract.

The existing `trips/[tripId]/index` becomes Overview. Move or reuse the existing metadata editor as a separate reachable Details task without losing fields, validation, guarded save/delete or conflict recovery. Preserve externally addressable legacy routes and their Back behavior. Creation currently returns via `router.back()`; change successful creation to open the **returned new trip ID's Overview**, without allowing Back to resubmit the completed form. Cancel/hardware Back must create no trip or queued operation.

Normal global navigation is Trips / Saved / Profile; normal trip navigation is Overview / Plan / Places / Money / More. Never show both bars together. Use icon plus label and actual selected semantics. At large text reflow the same trip destinations into the accepted two-column arrangement, keeping labels/targets reachable above safe-area insets. Preserve Android Back and originating trip/day/visit/scroll context; no route pushes or data writes during render.

In this slice Plan opens its existing working route; Places opens the existing trip Wishlist/saved-place continuation. Route ideas opens the existing Explore route and stays out of Places. Add no dummy replacement pages for those functions. Preserve the app's current auth/recovery/deep-link entry flow; the new shell stays inside its existing protection.

Global Saved has no accepted personal-collection authority: use the specified unavailable explanation with a working choose-trip -> trip-Places continuation, not an invented empty collection. Profile exposes only current account/profile/session capabilities and existing guarded sign-out/unsent-change behavior. Do not fabricate editable preferences. More links only to implemented tasks and the in-slice sync details. Future actions are omitted or explicitly explained; no inert buttons, fake menus or blank destinations.

## 5. Real screen behavior

**Trips/create:** read runtime `trips`, including optimistic overlays and actual pending/conflict state. Distinguish genuine empty, loading, failed read, cached offline and locked states. No Saved/Profile body duplication. Preserve current creation fields: title, destination summary, supported currency, expected travelers, optional start timezone and notes. Keep validation, default currency source and values after failure. Duration/dates/boundaries that belong to route/plan contracts use their existing configuration flow; do not add an unpersisted creation field or new Trip schema to imitate a synthetic renderer. A fresh trip has no invented route/days/dates/booking/activity or budget. Explain unset facts and offer the existing next planning action.

**Overview:** show actual trip name/destination, stored/effective phase with correct provenance, dates/unset, duration from the current plan, travelers/currency, departure/end boundaries, current chosen candidate name/path, original budget/current forecast completeness and actual Needs Review facts. Resolve chosen identity from the plan's `source_candidate_route_id` and real authorized route data; never present the first/default/anchor candidate as chosen. If the candidate cannot be read, retain available plan facts and explain the unavailable identity. Needs Review and sync conflicts are distinct counts/states, not aliases for pending work.

The primary navigation is Exploring -> Route ideas, Planning -> existing Plan, Active -> read-only Today, terminal -> lawful retained records/summary. Archive does not offer Resume travel; preserve existing lawful restore access where already implemented, without introducing a new lifecycle editor. Derive time-sensitive phase from accepted B4 effective state, including its unavailable/unanchored reasons. Do not introduce a client-wall-clock state machine or mutate lifecycle on open. Technical enums/hashes/cursors do not become ordinary product copy.

**Today:** consume `loadTripTodayLocalFirst`, preserving its typed availability, exact verified source basis, UTC ordering, local timezone/day/leg and existing status/history information. Show cached/unverified/bootstrap-required states honestly. It is read-only: opening, refreshing, navigating or choosing a row must not activate/complete a trip or enqueue execution commands. Do not advertise Done/Skip/Delay/booking actions before their slice. Do not fabricate UTC for RELATIVE_DAY or flatten cross-zone/midnight information.

**Money:** use `loadTripBudget` and existing exact money/display helpers. Keep original baseline immutable and distinct from forecast, unknown/incomplete and not-set states. No unsafe Number conversion of canonical minor-unit strings, invented rates or unknown-as-zero totals. Do not expose functioning expenses/refunds/actual-spend editors, or an unsupported future feature as an ordinary empty form.

## 6. Data ownership, stale reads and security

Use the existing `useAppRuntime` composition: `trips`, `accountProfile`, `localDataRevision`, `loadTripPlan`, `loadTripBudget`, `loadTripCandidateRoutes`, `loadTripWishlist`, `loadTripPendingChanges`, `loadPendingOperation`, `loadTripTodayLocalFirst`, `evaluateTripEffectiveStateLocalFirst` and current auth/sync state. Confirm actual signatures and typed availability before use. Mutations remain `createTripLocalFirst`, `updateTripLocalFirst` and already-supported guarded operations; no new execution mutation UI is assigned.

View models and temporary form state are permitted; screen-owned SQL, direct endpoint reads as a competing authority, AsyncStorage, browser/prototype globals or a parallel React Query data collection are not. Existing SQLCipher overlays/coordinator own persisted domain/pending state. Keep v3 enabled as accepted, old v1/v2 queued fingerprints intact, and all B4 guards unchanged.

Bind asynchronous screen reads to the active account/session, trip and local revision. A slow result from trip A must not overwrite trip B; a stale plan/candidate/budget aggregate must not manufacture chosen-route or phase facts. Invalidate/reload safely on source change, handle `ScopeAccessRevokedError`/`StaleTripBasisError`, and discard late results before setting view state after lock, revocation, sign-out or navigation. Preserve B4-F7 source-basis and B4-F8 post-final-await guards; do not bypass them with a simpler selector.

Keep `ProtectedRouteGate`, lock-before-content, crypto lock/purge and account transition ordering. Hide protected content and navigation immediately even when a save is busy. Temporary security lock preserves lawful account drafts for reauth; it is not ordinary user cancellation. Back/Cancel semantics must not leak drafts across accounts. Keep sensitive content out of route parameters, logs, diagnostics and error metadata.

## 7. Quiet sync line and details

One consistent quiet pressable sync line per migrated screen opens More/sync details; retain >=48dp hit bounds despite small text. No Overview-only oversized Offline & sync button, duplicate banners for routine pending state, or generic green success panel after a local write. Necessary security/error banners retain their role.

Derive local pending, conflicted, failed, offline, syncing and actual acknowledgment from current runtime/operations. Offline does not erase a conflict. Use truthful copy such as Saved on this device / Waiting to sync / Needs review. Provide a read-only list of actual authorized changes by operation ID, with understandable scope/dependency status and no arbitrary three-change cap. Keep coordinator-owned retries/backoff and existing supported R1.1 recovery links working. A v3 operation must not be sent to the wrong R1.1 structural/materialization recovery family: show its truthful detail and bounded unavailable explanation where its new editor belongs to B5.3. No Force all, queue mutation, fresh-preview-as-ACK or fabricated resolution.

## 8. Delivery order and reviewability

Work in coherent verified stages: (A) source/route/state mapping and shared semantic foundation; (B) real Trips/create/Overview plus preserved metadata task; (C) functional shell and read-only continuations/sync details; (D) interaction/layout/security regression and English handoff. Record mapping before dependent implementation; do not stop after a plan or a component gallery.

Ship actual native app route/screens, not an HTML prototype, separate proof application or fixture showcase. Include an inspectable presentation receipt for the actual B5.1 screens: normal and large-text rendering, the exact screen states and source. Native screenshots require an actual build/device or emulator; source/host renders must be labeled as such. Preserve the selected design as the comparison reference, not a new mockup that silently changes it.

If a genuine accepted runtime contract is missing, document the exact dependency, preserve user-visible truth and complete independent work. Do not invent APIs/domain fields or expand backend scope. New frontend composition/routes within the stated scope are your responsibility, not a reason to ask the owner to choose components.

## 9. Verification and handoff

Complete every [B5.1 criterion](r1-2-b5-1-acceptance-checklist.md) with meaningful evidence. Required journeys include real creation -> new Overview -> Details -> return; cancel/Back zero writes; every global/trip destination and old deep link; chosen/no-chosen/missing candidate; unset/relative/dated plan; pending+offline+conflict precedence; read-only Today/Money; source changes, slow reads, temporary lock, revocation and account switch; single-flight save and preserved metadata dirty fields.

Cover ready/pressed/focus/busy/unavailable/error/offline component states. Exercise live font/width changes at scales 1 / 1.45 / 2 and widths 360 / 407dp, complete navigation words, retained form values, safe area/keyboard and long Unicode/exact-money content. Contrast checks must use the actual authored token/state pairs. Host assertions do not certify native glyphs, touch geometry, TalkBack or human IME behavior.

Run current locked mobile commands: `node node_modules/typescript/bin/tsc --noEmit`, `node scripts/generate-api-types.mjs --check`, full standalone `node node_modules/jest/bin/jest.js --watchAll=false --runInBand`, Expo config validation and a **fresh** `node scripts/check-android-bundle.mjs`. Preserve B1 conformance, all B4 security/source-basis/recovery regressions, current R1.1 UI/router/auth/font suites and the T1 warning history. Record any failing run/rerun honestly; do not delete assertions, suppress warnings or loosen checks merely to obtain green. Run affected backend/document guards and repository hygiene/whitespace checks; broader backend/PG work is unnecessary for a frontend-only diff.

Use production runtime/store integration in proportionate tests for zero-write read/cancel behavior, queue-backed creation/pending state and lock/stale-read boundaries; mocks may control I/O/scheduling but cannot be the only proof that a real user journey saves correctly. No synthetic itinerary is production content. Full integrated APK/security/reboot/SLA/participant release proof remains B6; do not request a phone or declare release readiness solely to finish this slice.

Create `engineering/r1-2-b5-1-evidence.md`: checklist-to-source/test mapping, exact routes and supported continuations, before/after presentation comparison to approved artifacts, data/unknown-state decisions, ordered commits, exact commands/cwd/counts/failures, source-matched CI/run/job provenance, fresh versus reused results and outstanding B5.2/B5.3/B5.4/B6 gates. Committed Markdown links must resolve in a clean checkout; cite local-only review documents as code paths unless their inclusion is separately authorized. Do not commit dangling links to untracked reviewer reports.

## 10. Git and stopping point

Follow the existing verified-stage Conventional Commit/push authorization, repo-local identity and applicable engineering-guideline constraints. Stage explicit B5.1-owned implementation/test/evidence paths and inspect cached diffs. Entry reviewer/UX/user files, including this prepared prompt/checklist and prior acceptance reports, are not yours to sweep into implementation commits. Never blanket-stage, force-add ignored `docs/`/`.local/`, include `.vscode/`, rewrite history, fabricate work/test/CI/timestamp evidence, upgrade dependencies or deploy. Preserve actual check times independently of any authorized commit metadata policy; report infeasible constraints honestly.

Finish **READY FOR INDEPENDENT REVIEW — R1.2-B5.1** with exact commit range/status and checklist evidence. Do not claim all B5 or R1.2 complete, start later slices automatically, change the approved concept, or claim physical/native/participant results that were not observed. The Architect will independently review the submitted commits and acceptance evidence.
