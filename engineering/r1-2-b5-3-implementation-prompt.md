# R1.2-B5.3 — Execution, Protected Records and Per-Change Recovery

2026-12-16, Asia/Bangkok. **PREPARED FOR IMPLEMENTATION — CHATGPT SOL 6.1, EXTRA HIGH.** Use the owner's selected model/reasoning setting in the implementer chat; this file does not change it. The owner requested B5.3 after independent B5.2 acceptance. This assignment authorizes only the bounded work below, through tested implementation and an English handoff. Preparation changes no application code. Independent acceptance remains with the Architect/Reviewer in the original review chat.

## 1. Entry, role and authority

Act as Lead Frontend Implementer for TravelPartner in `D:\Project\TravelPartner`. Deliver **R1.2-B5.3** in the actual native application. Continue through mapping, implementation, meaningful integration tests and evidence; do not stop after a plan, representative prototype or component gallery. Finish **READY FOR INDEPENDENT REVIEW**, without self-acceptance or automatically starting B5.4/B6.

Accepted B5.2 is **`5f69ff731802d342c49a58e12bc534d3c3b361cd`**, remediation production/test source **`550f031a2f3737eccf08482999b1f326a3db2101`**. B52-F1/F2/F3 are closed; 24/24 bounded criteria pass. Fresh reviewer full mobile checks passed 28 suites / 259 tests, and the exact three previously failing independent correctness probes passed. English acceptance/status records were published separately at **`305b320968100496c308ef27f55a34f555a64b56`**; the preparation documents for B5.3 follow that documentation baseline. Inspect actual newer commits before relying on this snapshot.

Earlier acceptances remain: R1.1 `93fdc28`, JOB-01 `28be72d`, B0 `05c6435`, B1 `6e5eede`, B2 `bbbea016`, B3 `611f251`, B4 `941568808b18fafedc2821b38189eaa93aeaadbc`, B5.1 `12ed703`. ADR-007 Candidate 1 is settled. B4-F1–F8 and B51-F1/F2 remain closed. The historical R1.1 checklist P3 already has its runbook closure label. Preserve platform deferrals, DUX acceptances and all current native/offline/security/time/money/domain contracts. Do not restart Foundation/JOB-01 discovery.

Read in order:

1. This assignment and [B5.3 independent checklist](r1-2-b5-3-acceptance-checklist.md), [review register](review-register.md), [B5.2 final review](r1-2-b5-2-final-review-2026-12-16.md), its [checklist](r1-2-b5-2-acceptance-checklist.md) and [remediation evidence](r1-2-b5-2-remediation-evidence.md), then the current [milestone plan](r1-2-execute-solo-implementation-plan.md).
2. [DUX-05 handoff](ux/dux-05-implementation-handoff.md) and [mapping](ux/dux-05-screen-mapping.json), [DUX-01 acceptance](ux/dux-01-acceptance.md), [DUX-02 foundations](ux/dux-02-foundations.md)/[tokens](ux/dux-02-tokens.json), [DUX-03 screen specifications](ux/dux-03-screen-specs.md)/[remaining-scope matrix](ux/dux-03-state-and-release-matrix.md), and especially [DUX-04 interaction corrections](ux/dux-04-interaction-refinements.md).
3. Frozen tracked [DUX-01 reference](ux/prototypes/dux-01-review.fragment.html), [DUX-03 reference](ux/prototypes/dux-03-review.fragment.html), their JavaScript/styles and canonical [brand sources](ux/brand/README.md). Later DUX-04 interaction corrections override older examples; DUX-02's system font overrides the web font. Rejected Warm/small-control previews are not authority.
4. [B4 runtime contract](r1-2-b4-mobile-runtime-contract.md), [B4 final review](r1-2-b4-final-review-2026-12-15.md), accepted B1/B2/B3 domain/server/clock contracts, actual `AppRuntimeContextValue`, `offlineExecution.ts`, normalized store/coordinator/time services and relevant tests. Confirm current signatures; some historical prose abbreviates local preview names.

Check applicable AGENTS.md in ancestors/affected directories, entry Git status/index and recent history before edits. At preparation only `.vscode/` is untracked; prior English review/assignment/checklist history is now versioned. Preserve user changes, `.vscode/`, ignored Vietnamese `docs/` and `.local/`. Those ignored directories must never be committed/pushed or copied wholesale into tracked files. All engineering/product artifacts are English; Unicode user/place content is preserved. Vietnamese discussion with the owner remains allowed.

## 2. Exact outcome and exclusions

| B5.3 family | Assigned implementation |
| --- | --- |
| Today and execution | Extend the existing real Today view with lawful status/pin/detail/edit entry and clear current/history/Needs Review sections, using accepted B4 reads and commands |
| Delay / Ripple | One reversible editor over the actual saved day, live inline impacts, explicit per-item choices and one atomic save |
| Disruption / transport | Manual disruption/defer/swap and lawful transport-switch/combined-impact flows, exact scope, honest supplied facts/unknowns and protected-service decisions |
| Booking, lodging and Needs Review | Functional lists/details/forms, real supported fields, protected target/time/cost/history and lawful edit/reattach/local cancellation |
| Checklist and trip settings | Real CRUD/status/due-date/context, independent queue behavior, accepted Yellow preferences/thresholds |
| Trip lifecycle / boundaries | Explicit guarded Start/Complete/Cancel/Archive/Restore and boundary-impact tasks using B3/B4 authority; existing lawful Trash recovery where applicable |
| Per-change sync recovery | Connect actual v3 conflict entries to their correct editors/current source, renewed decisions, atomic reapply or identified discard; preserve existing v1/v2 recovery |
| Navigation continuity | Real entry/return links from Today, Plan/protected rows, Overview review/lifecycle actions and More; all existing B5.1/B5.2/R1.1 routes retained |

Implement all of these families; do not defer an assigned core path merely because a prototype shows fewer fields or its integration is labeled S. The state matrix defines additional required field/exception behavior. Use existing canonical input/contracts to fill field-level detail within the frozen concept; routine frontend decisions belong to you. Where a genuine missing backend/domain authority is established, document the exact dependency, complete independent scope and report the affected criterion honestly. Do not invent authority, silently omit supported fields or declare acceptance.

Excluded: B5.4's whole-milestone integration/polish sign-off; B6 physical Android/security/clock/reboot/SLA/TalkBack/IME/participant certification; backend/schema/domain/protocol redesign; worker/clock reinvention; dependencies/SDK/native maps; global collection persistence; native launcher/splash/full dark-mode rollout; R1.3 expenses/refunds/Vault/reminder delivery; provider purchasing/cancellation/refunds; collaboration/optimizer/community; cloud provision/deployment or history rewrite. Existing reminder *state hooks* remain as accepted; do not add OS permission/delivery/scheduling UI. Preserve supported existing functionality while its assigned presentation is integrated.

## 3. Presentation and navigation

Retain **Monochrome Journeys revision 3** with accepted DUX-02/04 corrections and B5.1 shared tokens/theme/primitives: original normal-screen hierarchy, charcoal/white, restrained Wayfold apricot, rounded surfaces/pill actions, quiet status line and floating labeled navigation. No new concept/logo/theme or blanket color changes.

Global Trips / Saved / Profile and trip Overview / Plan / Places / Money / More remain; show one bar at a time. Large text uses the accepted complete-word two-column trip navigation. New execution/record/recovery screens are bounded continuations, not extra primary tabs. Preserve trip/day/visit/DayTrip/transfer-side/scroll and real Android Back/return intent. Keep actual existing route wrappers/deep links usable. Make protected booking/history/review records reachable from their context rather than routing every task through an unrelated generic form.

Use system sans-serif and existing adaptive primitives, >=48dp non-overlapping actions, visible focus/pressed/unavailable/error states and opaque named busy state. Field identity, values and lawful drafts survive 360/407dp × 1/1.45/2 live reflow. No fixed-height clipping, font cap, split human navigation words or adaptive-key editor remount. Product copy explains actions and consequences; wire enums, raw hashes, IDs, tokens and fixture controls do not become ordinary labels. Use real data or neutral/explicit unknown surfaces, never synthetic itinerary/provider/photo content.

## 4. Runtime ownership and allowed seams

Map actual types and route/data/command ownership before dependent code. Use existing normalized authorized overlays, runtime and coordinator. Current relevant runtime names include:

- Reads: `loadTripScheduleItems`, `loadTripBookings`, `loadTripLodgings`, `loadTripChecklist`, `loadTripPlan`, `loadTripBudget`, `loadTripWishlist`, `loadTripPendingChanges`, `loadPendingOperation`, `loadAllPendingChanges`, `loadTrashedTrips`, `loadTripTodayLocalFirst`, `evaluateTripEffectiveStateLocalFirst`, `evaluateTrustedClockNow`, `evaluateTripConflictsLocalFirst` and `getV3BootstrapStatus`.
- Execution: `queueScheduleItemSetStatusLocalFirst`, `queueScheduleItemPinToggleLocalFirst`, existing ordinary schedule create/update/delete; `previewRippleShiftLocalFirst` / `previewRippleShiftOnline` → `queueRippleShiftApplyLocalFirst`; `previewDisruptionRecoveryLocalFirst` / `previewDisruptionRecoveryOnline` → `queueDisruptionApplyLocalFirst`; `previewTransportSwitchLocalFirst` / `previewTransportSwitchOnline` → `queueTransportSwitchLocalFirst`.
- Records: `queueBookingUpsertLocalFirst`, `queueBookingCancelLocalFirst`, `queueNeedsReviewResolveLocalFirst`, `queueLodgingUpsertLocalFirst`, `queueLodgingDeleteLocalFirst`.
- Checklist: `queueChecklistItemCreateLocalFirst`, `queueChecklistItemUpdateLocalFirst`, `queueChecklistItemSetStatusLocalFirst`, `queueChecklistItemDeleteLocalFirst`.
- Lifecycle/settings: `queueTripActivateLocalFirst`, `queueTripCompleteLocalFirst`, `previewTripCancelLocalFirst` / online → `queueTripCancelLocalFirst`, `queueTripArchiveLocalFirst`, `queueTripRestoreLocalFirst`, `previewTripBoundariesLocalFirst` / online → **`queueTripUpdateBoundariesLocalFirst`**, `queueTripSettingsUpdateLocalFirst`.
- Recovery: `resolveRepreviewReapplyLocalFirst`, `resolveRepreviewDiscardLocalFirst` and actual conflict/pre-image records. Inspect their parameters and B4 validation/atomic semantics; the screen does not author a replacement queue protocol.

Thin read-only preparation/exposure is allowed where necessary for an editor, by reusing the exact existing preparation/domain evaluator and current authorization/source checks. Keep authoritative validation inside the existing atomic mutation transaction as well. Do not copy the domain engine into screens, add generic public bypass parameters or weaken B4 guards to make UI succeed. Genuine new contract requirements are explicit dependencies rather than invented wire fields.

No screen-owned SQL, direct API/cache authority, second queue/persistence/clock, AsyncStorage product state, prototype globals or new dependencies. After v3 bootstrap, normalized records plus ordered pending effects remain the sole authority; bootstrap-required must not appear as a genuinely empty collection. Preserve old v1/v2 queued fingerprints and B4 F1–F8 security, temporal, source-basis, recovery, dependency and post-final-await guards.

## 5. Today and lawful execution status

Keep B4's UTC-ordered/cross-zone/midnight timeline, exact visit/day/transfer/DayTrip, protected booking buffers, local timezone context, effective lifecycle and due checklist context. Distinguish upcoming/current work, DONE/SKIPPED history, unscheduled/deferred items and actual Needs Review without fabricating a dated current day for RELATIVE_DAY. A terminal/retained/read-only trip remains truthful.

Opening, refreshing, reading or navigating Today never activates/completes a trip or queues an execution command. Use explicit commands for lawful Done/Skipped/correction and pin actions, with accepted state/fixity guards, repeat protection, actual pending state and preserved history. A booking's actual reservation is unchanged by activity status. Do not implement SKIPPED as delete or return DONE work to the upcoming timeline by filtering loosely.

Cached Today remains usable when time is unanchored; display its precise provenance/reason. Only actual time-sensitive gated actions wait for a valid trusted basis. Do not use ambient device wall time, guessed timezone or a new client lifecycle machine. Protect the accepted B4 effective-state source-basis and disposal checks.

## 6. Delay: the owner's final interaction contract

This contract is mandatory and overrides older extra-preview/proof behavior:

1. Open with **zero additional delay** against the latest saved schedule, including already queued optimistic edits. Input, before/after intervals, affected flexible records, protected bookings/buffers and required individual decisions live in one workspace. Refresh validation/preview internally; no separate Preview or Update decisions page/click.
2. **Shorten / Skip** modify only this unsaved proposal, with **Undo shortening / Undo skip**. Recompute from the unchanged saved source, never cumulatively shorten an already proposed copy. Input or source changes invalidate stale results and choices that need renewed decisions.
3. **Reset changes** clears only this proposal and stays in the editor. It preserves earlier saved adjustments, queued intents and source/history. It never restores an older itinerary.
4. **Cancel changes**, ordinary Back or deliberate navigation away clears only this unsaved delay workspace and returns safely to Today/origin without a domain write. Temporary security lock is not deliberate cancellation: hide first and preserve the lawful account draft for reauth.
5. **Save changes** revalidates the current basis/decisions and queues exactly one atomic operation, then returns to Today with actual device-local pending state. Busy is synchronous single-flight and prevents competing save/cancel/reset decisions. A local transaction failure retains the draft. Unchanged, invalid, stale or unresolved proposals cannot save; an explicitly authorized KEEP_NEEDS_REVIEW decision is a resolved decision that retains Red, not green feasibility.

Ripple/Disruption Skip maps to **`SKIP_TO_BACKUP`** within that atomic command: actual `execution_status = SKIPPED`, `schedule_status = UNSCHEDULED` and lawful Backup effects where applicable. Retain original visit/date/history, exclude it from upcoming work and keep Places' accepted current-versus-history display correct. Do not queue a premature standalone set_status/delete/wishlist write while choosing a proposal. Standalone execution-status tasks use their dedicated accepted adapter under its own guards.

Never shift/shorten/skip protected HARD_BOOKING/PINNED/DONE or unrelated day/visit/DayTrip work. Every affected Red record requires its own lawful decision; one choice does not acknowledge all. Preserve exact seconds, whole UTC interval/DST containment, relative-day overflow rejection and proper selected-day identity. Unknown travel/hours stay unverified. The owner case of preserving a fixed museum at 13:30 must prove the flexible adjustment without moving that booking; use a valid real fixture, not hard-coded product content.

## 7. Disruption, travel and exact money

Disruption inputs are Delay / Cancellation / Place closed / Bad weather plus actual supplied delay/location/facts. Use supported location fallback with clear unknown distance; do not infer GPS/provider facts or introduce an optimizer. Defer/swap candidates retain exact eligible visit/day/DayTrip/anchor and current travel/hours basis. A closure cannot become feasible through shortening or Keep. No cross-DayTrip reuse or unrelated record movement.

Transport distinguishes changing travel **to** a booking from replacing the booked service **itself**. Show duration/cost delta versus the stored plan separately from a supplied live quote, including source/date/unknown and check-in/access/buffer breach. A protected destination stays fixed. Booked-service replacement requires the actual permitted detachment decision and retained source record/history; it never cancels or refunds with the provider.

Where the accepted adapter supports transport plus ripple, produce one combined preview and one atomic apply; do not save transport and then shift with a second command. Preserve legal transport modes/settings and protected items. Explain an unavailable combined case rather than substituting a fixed-booking move.

Use the design's numerical case as a **test fixture**: old 15 min / 150,000 VND, new 40 min / 20,000 VND, quote 350,000 VND → +25 min, −130,000 versus plan, −330,000 versus quote; check-in deadline and fixed departure remain distinct. Keep canonical minor-unit strings/currency exponents/FX provenance and commitment replacement; unknown is not zero. Immutable original budget and actual-spending exclusion remain. No expenses/refund fields or unsafe Number conversion.

## 8. Bookings, lodging, Needs Review and tours

Implement real lists/details/forms for supported booking kinds/target kinds and exact LEG/TRANSIT/BOUNDARY_TRANSIT/DAY_TRIP identity. Preserve required dates/times, overnight end dates, local/fixed basis/zones/DST, source, participants, booking references/privacy, costs/unknown, linkage, buffer and confirmation state. Recording an external reservation is not purchasing it. Full supported fields cannot be replaced by the small prototype example.

Use the dedicated booking adapter for protected timing/fixity/cancellation. Copy says **Mark booking cancelled in this plan**, with a clear statement that the external reservation is unchanged. Retain source/history and accepted linked schedule/commitment effects atomically. Do not silently detach fixed records, set booking status from a completed checklist or clear review merely because a card was opened.

Needs Review reads actual entries/source records. Offer only valid REATTACH / EDIT / MARK_CANCELLED and actual allowed target/day/time decisions; a matching city label does not validate reattachment. Detached/future/out-of-range records retain history and source identity. A Keep separate/Keep draft action is not resolution. Display current impacts and preserve draft on invalid/stale basis.

Lodging supports actual multiple segments per visit, check-in/out dates/times/address/occupants/cost and linkage, with overlap/gap/transfer/luggage/rest information to the extent supplied by accepted facts. Zero-night purposeful stops and overnight-on-transport exemptions must not create false missing-hotel warnings. Never invent hotels/travel allowances or double-count linked commitments.

Connect existing/new protected tour entry to lawful COMPOSITE_TOUR / booking contracts where supported: pickup, child-place identity/stops/meals and protected timing. Preserve child-place current-visit semantics. Do not downgrade a composite tour to a free/rest item or route its booking changes through the ordinary B5.2 editor. Where no provider source exists, allow lawful supplied/manual record entry and show unknowns rather than generating provider facts.

## 9. Checklist and alert preferences

Provide real create/edit/delete/status tasks using the accepted title/phase/link/due-date/notes fields. English **Not started** maps to **NOT_STARTED**, followed by IN_PROGRESS/DONE/SKIPPED; historical prototype TODO is not a wire enum. Date-only due values remain date-only, with no invented midnight/timezone. Preserve actual linked place/booking identity; DONE never creates/promotes a booking.

Checklist work remains usable and independently queued when a separate plan/execution dependency chain is conflicted. Keep terminal/status guards and received entitlement rules. Existing domain reminder-stop hooks remain truthful; no notification permission/request/delivered UI in R1.2.

Trip alert preferences use real existing settings: long-travel threshold **15–300 minutes**, continuous activity **2–12 hours**, and only supported Yellow toggles/defaults. Keep typed validation, reset scope and pending state; no preference hides Red, security or stale-source failures. Do not silently normalize invalid typed input into a successful save.

## 10. Lifecycle, trusted clock and boundaries

Expose explicit confirmation and safe return for the accepted lifecycle actions; derive availability from real stored/effective state, actual boundaries and B3/B4 clock/command guards. Start obeys the 24-hour early-activation window and fails closed where trusted time is required/unanchored. Cache/Today usefulness remains separate. Read/open/navigation must not enqueue lifecycle transitions.

Complete does not finish unrelated checklist/booking work. Active cannot be directly archived; Archive preserves previous status and Restore preserves terminal history rather than reactivating Completed/Cancelled. Existing Trash restore uses explicit `restoreKind` and accepted 30-day authority; do not implement permanent purge. Show unsent-change/consequential warnings and preserve unrelated operations.

Boundary edits preserve actual start protections, each boundary's own IANA timezone and exact UTC instants. Earlier finish/current-status changes show affected HardBookings/schedule/commitment consequences and require the actual current preview/acknowledgments/decisions, including accepted parking behavior. Never use date-only/string comparisons or a fake now parameter to bypass full interval/start-window guards. Obtain temporal authority from the existing clock/runtime/server path; do not use a replayed ACK/historical timestamp as current server time.

## 11. Per-change conflict recovery and offline truth

Extend the existing Sync Details/operation routes with **correct v3 command dispatch**, preserving v1/v2 recovery. Replace the B5.1 next-slice-unavailable notice only when the corresponding assigned recovery is real. Bind actual operation ID, account/scope/entity, preserved intent/pre-image, latest authorized basis and causal dependencies. Differentiate schedule/booking Needs Review from sync CONFLICT and pending states.

The list has no arbitrary three-entry cap. It shows affected record/day and understandable **Needs review / Waiting for an earlier change / Waiting to sync**, not implementation fingerprints as primary copy. A conflicted chain does not disable independent checklist or another trip. Offline does not hide a conflict; after local save do not claim Synced until genuine ACK/pull reconciliation.

For 409 REPREVIEW_REQUIRED/version conflict: retain the actual draft, obtain current authorized source by the accepted coordinator path, reconstruct the correct command/editor, regenerate/revalidate required impacts and renew decisions. Current local preview alone must not be portrayed as a newly fetched server basis. If the required latest basis cannot be obtained offline, keep the draft and explain the exact unavailable step. Do not load a supplied stale fixture or offer Force all/overwrite-latest. Use existing atomic reapply/discard semantics, including operation identity/order/dependency handling; screens do not author their own ID rewrite, optimistic-effects bundle or stale hash workaround.

Discard names **only the identified local intent** and explains affected dependent work. It reverts the accepted local pre-image path, preserves unrelated/server records and revalidates dependents through the coordinator. Keep draft returns safely without pretending to resolve or sync. Reapply success is local queue state until ACK, not server confirmation.

410 recovery preserves pending/pre-images through verified snapshot/protocol swap; 426 blocks unsupported actions with an update explanation. Retry/backoff/429/5xx remain coordinator-owned. Do not add a competing retry loop or destructive queue reset. Screen recovery must survive a new conflict while reviewing, removed access, account switch, navigation and actual normalized-source changes.

## 12. Async, draft and security rules

Scope every load/preview/decision/save/recovery to account/session/runtime attachment, trip/plan, exact item/day/visit/DayTrip, source revisions and current input generation. Late A results cannot render into B or re-enable Save for new inputs. Recheck after final awaited reads and before committing/nav effects. Treat typed access/disposal/stale errors honestly; preserve current B4 F7/F8 guards.

Temporary lock hides protected content/navigation immediately, including during a busy mutation, and preserves only the lawful account draft for reauth. It is not delay Cancel/navigation-away. Explicit ordinary draft Cancel follows its own accepted task semantics; account switch/logout/revocation clears through the existing account/scope draft and crypto lifecycle. Any new transient draft keys must join appropriate purge paths so a revoked trip cannot recreate or expose them. Do not persist sensitive editor contents outside accepted account-scoped encrypted/RAM seams.

Keep stable semantic field/editor identities across typing, live reflow, errors and background return. No sensitive free text/references/credentials/provider payloads/full drafts in route parameters, telemetry or errors; only bounded IDs/return intent. Respect unsent-work sign-out warnings and existing key/session paths. No changes to SQLCipher/security/native plugins or screenshot policy are assigned.

## 13. Delivery stages and required verification

Create `engineering/r1-2-b5-3-mapping.md` before dependent implementation. Map exact existing/proposed routes, all assigned actions to real read/preview/queue/recovery methods, supported fields/enums, source/return/draft ownership, current versus historical records and read-only/unavailable states. Proposed route names in DUX JSON are not already implemented authority. Record any narrow shared read-only preparation seam and its transaction/source parity.

Use coherent verified stages inside this one batch: (A) mapping and Today/status; (B) delay/disruption/transport; (C) protected records/checklist/settings/lifecycle; (D) correct per-command recovery plus integrated batch regression/evidence. Stage boundaries are for reviewability, not permission to stop after the first stage or start B5.4.

Add meaningful production-route/AppProviders/real SQLite journeys and relevant actual coordinator/fault cases. Mocks may control I/O/time but cannot replace proof of queue/normalized/history/commitment effects. Include exact payload/operation counts and zero-write Cancel/Reset/read evidence. Retain B5.1/B5.2 and B1/B4/R1.1 assertions, including F1 coherent fixed-instant input, F2 scheduled/history truth, F3 context-aware Cancel, old async settling and source-basis/security checks. Do not weaken or suppress assertions/warnings for green tests.

At minimum cover: latest saved/previous pending delay baseline; Undo/Reset/Cancel/Back/reopen/save/local failure/busy; multiple Red choices and lawful Keep; fixed/pinned/DONE/unrelated scope; SKIP_TO_BACKUP history; stale preview races; closure/defer/swap; combined transport versus protected service and exact costs; booking/lodging/review/child places; independent checklist; trusted activation and terminal/restore/boundaries; three-plus dependent/independent operations; real 409/reapply/discard/410/426/ACK; lock/reauth/revocation/account switch and late await; cross-zone/midnight/DST/precision; every new screen's host hierarchy and 360/407dp × 1/1.45/2 reflow/target semantics.

Run current locked mobile checks from `apps/mobile`:

```text
node node_modules/typescript/bin/tsc --noEmit
node scripts/generate-api-types.mjs --check
node node_modules/jest/bin/jest.js --watchAll=false --runInBand
node node_modules/expo/bin/cli config --json
node scripts/check-android-bundle.mjs
```

Run operational-handoff document tests, repository hygiene and whitespace checks from root; run additional focused conformance/transaction checks justified by the actual thin seam changes. Reuse unchanged backend/native results explicitly; do not claim fresh PostgreSQL/native/device evidence. Record all failed/interrupted/isolated/rerun outcomes and exact-source CI if available. An isolated pass is not a full-suite pass. Native device/IME/TalkBack/security/SLA/participant acceptance remains B6; do not request a phone or create a separate proof app simply to finish this source/host slice.

## 14. Evidence, Git and stopping point

Create `engineering/r1-2-b5-3-evidence.md` with row-to-source/test mapping, exact ordered own commits/base/HEAD, real routes and fields, entry preservation, frozen design comparison, commands/cwd/results/counts/failures, transaction/zero-write/source/clock/queue proof, CI provenance, reused versus fresh evidence and remaining B5.4/B6/held gates. A source manifest may bind LF-normalized file hashes to a specific commit; do not overwrite an older manifest to make it appear current. All relative links must work in a clean checkout. Independent checklist dispositions stay with the reviewer.

The owner's standing instruction is to **commit and push after completing verified work**. Follow repo-local Git identity and applicable English engineering/commit guidelines, preserving actual check timestamps independently of commit metadata. Use coherent Conventional Commits (English subject <=72 chars), explicit B5.3-owned staging and inspected cached diffs. Verify each commit/source/identity and normally push to authorized **origin/main**. Never blanket-stage, include user `.vscode/`, force-add ignored `docs/`/`.local/`, rewrite history/force-push or fabricate test/CI/metadata evidence. Preserve this prepared assignment/checklist as the agreed contract; do not alter independent acceptances to self-approve your work.

If a real external permission/environment constraint blocks a publication or check, complete authorized independent work and report the concrete blocked action/result; do not call it PASS. Do not stop for routine frontend choices or ask for permission already established here.

Finish **READY FOR INDEPENDENT REVIEW — R1.2-B5.3**, reporting exact base/HEAD/own commits, push outcome, tests/failed-run history, evidence/checklist coverage and any genuine incomplete criteria. Do not claim all B5/R1.2 complete, start B5.4/B6 or reopen the accepted visual concept. The Architect/Reviewer will review specified commits independently.
