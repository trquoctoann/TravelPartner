# DUX-05 — Bounded Design-ready Implementation Handoff

> **Current B6 checkpoint — 2026-12-18:** [Independent review](../r1-2-b6-remediation-review-2026-12-18.md) retains B6 BLOCKED at `1a4e14d`, app `5239c65`. [SDK implementation decision](../r1-2-b6-sdk-lifetime-decision-2026-12-18.md) and [continuation/checklist](../r1-2-b6-sdk-continuation-prompt.md) authorize only two locked-version guards and final validation, preserving Monochrome Journeys revision3 layout/palette and all DUX acceptances. Current font1 familiar-owner feedback is not a successful live-font/novice/accessibility gate. Earlier dated checkpoints below remain history; no R1.2 release.

> **Current B6 review — 2026-12-17:** [B6 is partially verified / BLOCKED](../r1-2-b6-review-2026-12-17.md) at `bd6c70e`, application source `625a56f`. Native font reload draft loss, remaining Today latency and incomplete mandatory native coverage prevent acceptance. [ADR-009](../adr/009-process-local-draft-continuity.md) and the [continuation prompt/checklist](../r1-2-b6-remediation-prompt.md) define the next work. Earlier preparation-only paragraphs are dated history. DUX acceptances, Monochrome Journeys revision 3 layout/palette and prior platform deferrals remain unchanged; no redesign or R1.2 release is approved.

> **Execution checkpoint — 2026-12-16:** B5.1 remains accepted at `12ed703`; B5.2 is now **ACCEPTED LOCALLY at `5f69ff7`** (remediation source/tests `550f031`), B52-F1/F2/F3 CLOSED, 24/24 bounded criteria PASS. See the [final review](../r1-2-b5-2-final-review-2026-12-16.md), [checklist](../r1-2-b5-2-acceptance-checklist.md) and [review register](../review-register.md). B5.3 is now [independently ACCEPTED LOCALLY](../r1-2-b5-3-final-review-2026-12-16.md) at `7c4686a` (remediation source/tests `05c9f85`), B53-F1/F2 CLOSED, [checklist](../r1-2-b5-3-acceptance-checklist.md) **36/36 PASS**. The [assignment](../r1-2-b5-3-implementation-prompt.md) retains scope. Fresh reviewer full Jest passes 320/320 across 29 suites and the unchanged booking probe passes 1/1. B5.4 is now [independently ACCEPTED LOCALLY](../r1-2-b5-4-final-review-2026-12-16.md) at `c0f3a8d` (source/tests `1aa2270`), B54-F1 CLOSED, [checklist](../r1-2-b5-4-acceptance-checklist.md) **28/28 PASS**. Fresh reviewer full Jest passes 345/345 across 30 suites and both original correctness probes pass 2/2. The [assignment](../r1-2-b5-4-implementation-prompt.md) retains scope. The [B6 execution assignment](../r1-2-b6-implementation-prompt.md) and [36-row checklist](../r1-2-b6-acceptance-checklist.md) are now prepared using the [validation handoff](../r1-2-b6-validation-handoff.md). All criteria remain PENDING, core versus capability/UX evidence and inherited deferrals are explicit, and B6 remains unexecuted. No concept change or application fix by the reviewer. B6 actual validation/R1.2 sign-off retain their separate gates. Earlier dated addenda and failed-review/source snapshots remain historical; no approved design decision is reopened. English acceptance/status artifacts remain versioned, while ignored Vietnamese/local material stays unpublished.

2026-12-14, Asia/Bangkok. **DESIGN-READY for the bounded presentation and interaction contracts below.** This is a design handoff, not application implementation, B2 acceptance or R1.2 release approval. The Architect owns the routine frontend decisions. No further concept selection is needed.

**Execution addendum — 2026-12-15:** B2 is accepted at `bbbea016`, B3 at `611f251`, and B4 at `9415688` (production `2685eb7`, final tests `1f44442`, F1–F8 closed). The owner requested the formal first UI assignment; current local `engineering/r1-2-b5-1-implementation-prompt.md` and its acceptance checklist define the active first-slice scope. B5.1 is now independently ACCEPTED LOCALLY at `12ed703` (production `6a78092`, final tests `1261f79`): 22/22 bounded criteria PASS, B51-F1/F2 and standalone verification closed, fresh reviewer Jest 27/27 suites and 230/230 tests. Final local reviewer record: `engineering/r1-2-b5-1-final-review-2026-12-15.md`; the initial `92e5450` changes-requested record remains historical. They supersede the old template for execution. Statements below about ongoing B2 or future/nonexistent B4 adapters describe this handoff's 2026-12-14 source snapshot; current B5.1 uses the accepted typed runtime. The approved design, later-slice/HELD boundaries and evidence limits are unchanged. This dated addendum records the independent B5.1 acceptance without reopening the frozen design. B5.2 planning/compare/Places is next through its own bounded assignment; B5.3/B5.4/B6 and physical/native/participant evidence retain their gates.

## 1. Authority and deliverables

The owner selected Monochrome Journeys revision 3. Retain its layout, charcoal/white palette, restrained Wayfold apricot detail and hierarchy. Apply the accepted DUX-02 system-font/component direction and DUX-04 interaction corrections. Do not revive Warm Journeys or the small-control experiment.

Read in this order:

1. [DUX-01 acceptance](dux-01-acceptance.md), [DUX-02 foundations](dux-02-foundations.md) and [DUX-04 acceptance](dux-04-acceptance.md).
2. [DUX-03 screen details](dux-03-screen-specs.md), [remaining-screen/release matrix](dux-03-state-and-release-matrix.md) and [DUX-04 corrections](dux-04-interaction-refinements.md). Later corrections take precedence over earlier preview/Apply wording.
3. This handoff, [screen/action mapping](dux-05-screen-mapping.json), [first UI slice prompt](dux-05-first-ui-slice-prompt.md), [acceptance checklist](dux-05-acceptance-checklist.md) and [evidence](dux-05-evidence.md).
4. The [engineering milestone](../r1-2-execute-solo-implementation-plan.md) and its independently accepted contracts. A picture, fixture or component proof never overrides those contracts.

DUX-04 was committed as `52440341e8e523dc5ced6928e8faaf71754c5146`. The completed B1 review/B2 assignment was committed as `d47dc65`. B1 is accepted at `6e5eede`; B2 is in progress with Gemini and remains unreviewed. Gemini added migration/contract stage `ebcd7ce` during this handoff; its 16 changed paths contain no mobile files. This is a provenance check, not independent B2 review. Do not treat that Sync v3 draft or ongoing backend work as accepted APIs. Reconcile final generated types after B2 review, and record any material presentation gap rather than bypassing the contract.

## 2. Design-ready boundary and delivery order

The ready slice covers the accepted core presentation, entry/return behavior, source ownership, action semantics and exceptions in the mapping. It does not declare every one of the 78 synthetic renderers a completed native screen. Rows marked HELD retain their separate design/contract gates.

| Delivery step | Concrete scope | Entry gate / result |
| --- | --- | --- |
| DUX-05, this task | Source audit, exact existing/proposed mappings, component deltas, action/state contracts, assets/copy and acceptance handoff | Complete as a bounded design package; no app edits or fresh device claim |
| B5.1 — first presentation slice | Shared design roles, Trips/create/Overview and functional navigation continuations to existing screens; read-only Today/budget summaries and More links as needed | Formal B5 assignment after B2/B3/B4 acceptance. See the executable first-slice prompt; no early v3 activation |
| B5.2 — planning continuity | Route comparison, chosen-route identity, all-days chooser, Places, selected-day picker and ordinary one-save activity form | B5.1 plus accepted B4 execution read/write adapters; preserve complete existing R1.1 editing/structural/materialization features |
| B5.3 — execution and recovery | Today, delay, disruption/transport, booking/lodging/review, checklist, lifecycle and per-change sync recovery | Accepted B1 rules, B2 server contracts, B3 lifecycle and B4 local storage/queue/clock; no duplicate implementations |
| B5.4 — integrated acceptance | Complete loading/empty/error/pending/conflict/locked/terminal matrix, copy and full interaction/regression checks | All visible controls wired; source/host acceptance is separate from device/participant results |
| B6 and participant follow-up | Production Android/offline/security/clock/200%/TalkBack/keyboard and representative-user checks | Actual integrated artifacts and reported outcomes. DUX-04 owner familiarity is not first-time evidence |

B5.1–B5.4 are sequential slices inside the existing B5 batch, not new authorized engineering milestones. No UI code is assigned to Gemini's active B2. An earlier presentation-only rollout would require a separately bounded assignment and compatibility review; this document does not schedule one.

## 3. Production boundary and ownership

Use Expo Router wrappers under `apps/mobile/app/`, feature screens under `apps/mobile/src/features/`, shared primitives under `src/shared/ui/`, the existing bootstrap runtime and SQLCipher SyncStore/SyncCoordinator. These are the existing architectural seams. Proposed component/screen names below are implementation targets, not claims that those files already exist.

| Concern | Existing source / seam | Implementation instruction |
| --- | --- | --- |
| Authenticated navigation | `app/_layout.tsx`, `features/auth/components/ProtectedRouteGate.tsx`, `bootstrap/providers.tsx` | Preserve fail-closed startup, recovery/deep links and lock-before-content behavior; render the new shell inside the same gates |
| Trip and R1.1 reads | Runtime `trips`, `loadTripPlan`, `loadTripBudget`, `loadTripCandidateRoutes`, `loadTripWishlist`, `loadLocalPlaces`, `localDataRevision` | Derive view models from authorized local overlays. No screen-owned API cache or parallel collection |
| R1.1 writes | Runtime `createTripLocalFirst`, `updateTripLocalFirst`, `queueR11CommandLocalFirst`, structure/repreview actions | Preserve operation identity, versions, pre-images and accepted queue behavior |
| Execution rules | `domain/schedule/index.ts` and `domain/time/index.ts` | Reuse `previewRippleShiftTs`, `previewDisruptionRecoveryTs`, `previewTransportSwitchTs`, matching apply functions and `computeEffectiveTripStateTs`; no React or I/O in pure rules |
| Execution persistence | B2 normalized server authority; B4 SQLCipher v3 overlays and typed runtime adapters | Those mobile execution adapters do not exist at this baseline. Bind only after acceptance; do not send new commands through a v2 shortcut |
| Queue/recovery | `platform/sync/syncStore.ts`, `platform/sync/syncCoordinator.ts`, runtime `conflicts`/`loadPendingOperation`/repreview actions | Per-operation presentation over the existing queue. Extend through B4 contracts; never add another retry engine or store |
| Provider data | Existing runtime search/reverse-geocode/transit estimation, ADR-008 list-first | Keep source/freshness/unknown/manual/offline semantics. No MapLibre/SDK/provider upgrade or required live location |
| English copy | `src/i18n/en.ts` and existing i18n integration | Centralize product labels and errors; do not expose machine enums/hash/cursor fields as ordinary travel copy |

Read queries may assemble a view model; they may not mutate lifecycle or create data. Opening Today never activates a trip. Pending optimistic content is visible under its actual account/scope and never becomes server-acknowledged because a screen was opened.

## 4. Component and token handoff

The current production UI is still blue/grey (`shared/ui/tokens.ts`) with Paper MD3 light adaptation. The accepted design is not already applied. Migrate semantic roles through that single module and `theme.ts` in B5.1, and check every consumer, including authentication, error, lock and legacy screens. Do not install a second global theme or spread literal prototype colors through features.

| Production role | Accepted light value / source | Required delta |
| --- | --- | --- |
| background / surface | `paper` `#FFFFFF` | White/charcoal concept; use `soft` `#F5F5F3` for muted surfaces |
| textPrimary / textSecondary | `ink` `#202120` / `quiet` `#6E706E` | Keep explanatory status readable, including on muted surfaces |
| primary / onPrimary | `action` `#282A28` / `on-action` `#FFFFFF` | Charcoal primary CTA; no apricot primary CTA |
| Essential field/day/secondary boundary | `quiet` | Existing `line` is decorative only; it fails essential-boundary contrast |
| Warning content / surface / icon | `ink` / `orange-soft` `#FFF0E2` / `orange` `#B95209` | Orange body text on that surface failed the normal-text target; use ink text, icon and explicit wording |
| Error / information | Accepted `error` and `blue` pairs in the DUX-02 dictionary | Keep semantic meaning and explicit labels; do not invent a palette-wide success replacement. Existing semantic roles must stay readable during migration |
| Trip navigation | `nav`, `nav-text`, `nav-selected`, `nav-chip` | Labeled floating bar; selected state is distinct from route-comparison membership |
| Brand | Canonical charcoal/white/apricot `#FB9441` | Restrained identity facet; no general selection/status encoding |

The complete light/dark dictionary, resolved pairs and original failing pairs are in [DUX-02 tokens](dux-02-tokens.json). Preserve that audit history. Light is the first full-screen implementation target. Do not silently enable native dark mode from the partial component study; it needs a separately verified full-screen surface/focus/state audit. Preserve any already supported system preference and communicate actual support honestly.

| Existing primitive / proposed shared component | Required implementation behavior |
| --- | --- |
| `ScalableText`, `fontLayoutCore.ts` | Android sans-serif, scaling enabled to 2, no fixed line height; keep adaptive metrics and safe technical-token wrapping. Human words such as Overview must not split to fit |
| `AdaptiveScreenContainer` | Content-driven height and scrolling; safe-area/keyboard-aware. Its current font/width-keyed remount must not lose account-scoped form state or day/scroll context |
| `ActionButton` | Current loading uses disabled opacity and pressed opacity. Separate busy from unavailable: opaque Saving… with busy/disabled semantics, repeat guard, stable layout; existing neutral pressed pairs and visible hardware focus |
| `FormField` | Current minHeight 44 and error text need the accepted native >=48dp target and focus/error association. Preserve label, typed value, IME selection, on-screen keyboard and stable component identity across edits |
| `SectionCard` | Rounded 22dp reference, flexible height, correct heading semantics; retain adaptive spacing. Existing geometry is smaller, so measure rather than copying CSS boxes |
| Proposed `TripNavigation` | Same five trip destinations at normal text. At large font use the proven two-column reflow; no shrinking/capping text. Scrollable placement and bottom inset keep every target reachable |
| Proposed `SyncStatusLine` | One quiet, consistent pressable line per screen over real sync state, >=48dp target despite small text. Existing `SyncStatusBadge` is non-pressable; adapt centrally. Details live under More, not a special Overview button |
| `StateBanner`, existing R1.1 `StatusChip` | Use for actionable errors/warnings/identity, with text and source facts. Routine synced state does not become a large success panel. Preserve existing operational/security meaning |
| Proposed `DayChooser`, `PlacePicker`, `ScheduleActivityForm` | Exact day/visit identity, categories plus independent Must-go filter, inline constraint results, no duplicate day selection or ordinary preview page |
| Proposed `ImpactDecisions`, `DelayEditor`, `PendingChangeList` | Reversible keyed item decisions, current source basis, protected records, one save and per-change recovery. No fixture loader or fake acknowledgment |

Reference geometry is content padding 22, card radius 22, pill buttons, field radius 14, primary minHeight 52, field 50, day 62 and navigation 58. Native minimum actionable bounds are 48dp; icon/filter artwork can remain visually smaller with measured non-overlapping targets. Let text grow and reflow at 1/1.45/2 on 360/407dp. These are adaptive targets, not fixed screen heights or a new spacing concept. Preserve tap/press/focus/disabled/busy distinctions without changing the selected layout.

## 5. Screen and navigation continuity

Existing route wrappers stay valid for deep links and back stacks. Reuse them where the task remains the same. New route targets listed in the JSON are proposals to implement under B5, not live routes.

| Entry | Content / route result | Back and context |
| --- | --- | --- |
| Trips / create | Existing list/create screens restyled; travel essentials retained, no Saved/Profile body duplication | Create returns to the new trip Overview; cancellation writes nothing |
| Overview | Existing trip detail route becomes the overview presentation; keep existing metadata edit as a reachable separate task | Chosen candidate name/path, phase, dates/unset, days/nights, travelers/currency, boundaries, baseline/forecast completeness, actual review count and one phase-appropriate CTA |
| Route ideas / compare | Existing Explore/editor/compare wrappers; compare any chosen two of N | Third selection requests an explicit slot replacement, never silently adopts/removes a route. Back preserves pair/position; Current route and In comparison have different meanings |
| Plan | Existing plan route plus new exact-day/activity surfaces | Group by visit/stay; every day remains reachable up to 90. Preserve selected visit/day/transfer side and return to the same day after save/cancel |
| Places | Saved-for-trip and discovery entry over the existing wishlist/private-place sources | Existing wishlist deep link opens Saved for trip. Save-only stays unscheduled; Schedule opens eligible day/time. Plan-entry picker returns directly to that Plan day |
| Today / delay | B5.1 supplies the read-only Today continuation for the Active CTA; B5.3 adds the execution editors/actions | Show real local-day/zone/leg context, fixed bookings and flexible items. No inert execution buttons before their slice. Delay Cancel/Back returns to Today |
| Money / More | New navigation continuations using actual authorized budget and existing feature links | First slice Money is read-only baseline/forecast with explicit incomplete/not-set states; no functioning expense/refund CTA. More links available functions and sync details; no technical fixture controls |
| Global Saved / Profile | Existing separate global entry design retained, without body duplicates | Global collection remains HELD. Its explanation can lead to trip Places; never fabricate a personal collection. Profile/device access uses actual account/session contracts; unsupported preference edits remain unavailable |

Do not collapse former native capabilities into the smaller clickable sample. Route topology/cost editors, structural impact/materialization, private-place/duplicate choices, return-day-trip creation, existing trip edits, authentication, devices and recovery must remain reachable with their original guards. A detailed form marked S in the design matrix is not permission to remove its current implementation.

IDs and bounded return intent may be route parameters. Personal notes, booking references, credentials, provider payloads and complete draft objects must not appear in URLs/logs. Keep any persisted draft account-scoped through the accepted encrypted storage seam; temporary unsaved editor state is not another pending operation.

## 6. Action semantics and enum bridges

### Save a place and schedule a visit

Places detail Save as Must-go/Backup updates trip intent only. Show all existing scheduled visits accurately; saved and scheduled are independent dimensions. From Plan, carry the selected `leg_key`, day index, transfer side, optional exact DayTrip ID and current source revision into place selection/time entry. A same-city label never substitutes for visit identity. Out-of-city placement needs the lawful return-day-trip flow; it cannot silently create a main stop or reuse another day's DayTrip.

An ordinary valid new visit uses one **Add to Day N** action after inline interval/identity/warning review. Internal preview/apply remains mandatory where the domain requires it. An unexpected consequential impact, stale basis or unresolved Red leaves the draft on screen and requires fresh validation/decisions. Unknown hours/travel remain unverified, not green. Booking, structural, day-trip-creation and multi-record impacts still require explicit decisions. User input is preserved after errors and offline recovery.

Keep source seconds and the relative/fixed/local time basis through editing, even when a summary displays only hours/minutes. Do not truncate stored precision or invent UTC for a relative day. DST gap/fold choices and timezone/tzdb provenance follow the accepted time adapter; a fold shows the occurrence/offset and a gap requests a valid alternative. Preserve exact minor-unit strings and currency exponent/rate provenance; display rounding does not rewrite stored amounts.

### Delay, skip and cancellation

Use the accepted one-workspace interaction: additional minutes and live before/after impacts, explicit per-item choices, Undo choice, **Reset changes**, **Save changes**, **Cancel changes**. Reset clears only this unsaved editor and remains open. Cancel/Back/navigation away clear the unsaved editor and leave accepted records/older pending work intact. Saving is single-flight; busy prevents a competing cancellation or second save. A local transaction failure retains the draft. After a successful local queue write, return to Today with actual pending state; server rejection is a recoverable operation, not a fabricated rollback/success toast.

Recompute against the current saved schedule, never repeatedly shorten an already proposed copy. Reopening starts at zero additional minutes against that saved version. Input/source changes invalidate prior decisions and stale async preview responses; apply only the current revision/hash. Save is unavailable for unchanged, invalid, unresolved or stale proposals. Where the accepted domain permits explicit KEEP_NEEDS_REVIEW, show that consequence and retain Red; this is never a green feasibility result. The simple proof's disabled unresolved Save does not remove this domain option.

The B1 bridge is exact: **Skip this flexible activity** in Ripple/Disruption maps to `SKIP_TO_BACKUP`, with `execution_status = SKIPPED`, `schedule_status = UNSCHEDULED` and the actual returned Backup effect where applicable. Keep the historical record; exclude it from the upcoming timeline but expose it under skipped/history with original visit/date context. Do not implement it as delete or as a separate premature `set_status` write. A standalone Done/Skipped status task uses `schedule.item.set_status` under its own guards and never implies provider cancellation. The delay editor cannot skip/cancel a fixed booking or move PINNED/HARD_BOOKING/DONE work.

### Booking, checklist, disruption and lifecycle

Booking upsert/cancel and Needs Review resolution use B2 atomic command effects. Copy must say **Mark booking cancelled in this plan** where appropriate, with an explicit statement that the external reservation is unchanged. Never imply a refund/provider cancellation. Retain history, lawful target identity, exact local/fixed times and commitment replacement without rewriting the original budget.

The checklist's ordinary user label **Not started** maps to `NOT_STARTED`; the prototype's earlier TODO label is not a wire enum. Other statuses are IN_PROGRESS/DONE/SKIPPED. Completion never creates a booking. Date-only due values remain date-only; no invented timezone or midnight. Preserve independent checklist work while a different plan chain is conflicted. R1.2 hooks do not expose OS reminder-delivery controls.

Disruption uses explicit Delay/Cancellation/Place closed/Bad weather input and supplied facts. Defer/swap requires lawful target/day/anchor, all protected-item guards and fresh impact. Transport shows trip-plan delta separately from current quote, price source/unknown, lateness and explicit booked-service detachment. Combined changes save once atomically, never as a series of screen writes. No optimizer or vendor action is implied.

Lifecycle uses accepted B3/B4 effective state and trusted time. Show why Start is unavailable if unanchored/unset/outside its window; cached Today may still be useful. Never read device wall time into a competing state machine or let navigation activate/complete/archive a trip. Preserve exact terminal/restore behavior and unsent-change warnings.

### Several changes, failures and security

One status line derives pending/conflicted/failed/unavailable state from the actual runtime. Offline alone does not erase a pending conflict. Details identify the affected change, day/record and dependency: Needs review, Waiting for an earlier change, or Waiting to sync. A list has no hard-coded three-change cap. Details open by actual operation ID; scope revocation can remove access before rendering.

409 retains the draft and requires current authorized basis and renewed decisions. 410 follows verified snapshot recovery without discarding pending/pre-images. 426 explains an update requirement and blocks unsupported commands. Backoff/429/5xx stays coordinator-owned. Keep draft does not resolve a conflict. Discard names the identified local intent, explains dependency effects and does not delete server records or unrelated work. Fresh preview is not acknowledgment. Reapplying uses the existing B4 coordinator semantics; UI must not invent an operation-ID rewrite or stale forced apply.

Temporary lock hides trip content/navigation before rendering and retains lawful account draft for reauth. A security gate is not user cancellation: do not run the ordinary navigation-away draft cleanup when temporarily locking, and never delay hiding content because a save is busy. Revocation/sign-out follows current crypto erase and account transition ordering. Do not persist product state in AsyncStorage, browser storage or prototype globals. Sensitive free text must remain out of telemetry and error metadata.

## 7. Copy, assets and representative review fixtures

Required English labels: Current route; In comparison; Compare these 2 ideas; Saved for this trip; Not in your day plan; Add to Day N; Reset changes; Save changes; Cancel changes; Undo shortening; Undo skip; Skipped; Saved on this device; Waiting to sync; Needs review; Waiting for an earlier change. Avoid a bare Selected or Synced after only a local write. Format counts, exact minor-unit money and local dates/times through current helpers and i18n.

Canonical identity is in [brand/README](brand/README.md). TravelPartner remains the product name; Wayfold names its symbol. Use accessible live wordmark text, preserve proportions/clear space and use a monochrome/reversed mark on the appropriate background. Do not add a runtime SVG/font dependency. Header raster exports, Android adaptive/themed icon masks and splash exports need the assigned native asset work and visual check; the review icon is not a launcher acceptance receipt.

Prototype photography is illustrative and synthetic. Do not ship the synthetic Japan itinerary, fabricated provider facts or unverified external-reference images as customer content. Use a neutral existing-palette empty cover when no usable trip image exists; loading/error covers must not obscure trip identity or controls.

Minimum review scenarios: zero/one/many route ideas; three-or-more comparison selection; no chosen route and current chosen identity; unset/relative/dated plan; repeated same-city visits and transfer/day-trip scope; ordinary save-only versus Day 2 schedule; unknown hours; invalid time/DST gap/fold; delay undo/reset/cancel/save/skip after an earlier saved adjustment; multiple Red items; protected booking; three-plus independent/dependent queued changes; 409/410/426; lock/revocation; completed/cancelled/archive. Add real cross-zone/midnight/long lists at integration rather than treating the supplied Tokyo proof as complete coverage.

## 8. Held scope and acceptance decision

HELD: global personal collection authority; R1.3 expense/refund/Vault/reminder interfaces; R2/R3 collaboration/optimizer/community/provider purchasing; native maps/SDK upgrade; full native dark-mode and launcher rollout. Detailed S-only designs and unsupported full fields require their own bounded completion before a corresponding UI assignment. Preserve all existing current-release functionality meanwhile.

The [checklist](dux-05-acceptance-checklist.md) separates accepted handoff criteria from pending implementation/device/participant gates. DUX-05 does not reopen DUX-01–04 or remove their evidence limits. This handoff is complete for its stated slice, with no application code changes. Start the first UI slice only through its explicit engineering assignment after the recorded prerequisites.
