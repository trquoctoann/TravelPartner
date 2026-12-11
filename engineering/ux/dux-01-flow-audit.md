# DUX-01 Revision 3 — Planning Flow Audit

> Final disposition, 2026-12-11: **DUX-01 ACCEPTED — COMPLETE**, using the original Monochrome Journeys revision-3 interface. [Final acceptance](dux-01-acceptance.md) supersedes earlier pending/refinement wording below. Warm and small-control studies are not selected. Later component/usability/native/Design-ready gates retain their own scope; no unreported task outcome is inferred.


Date: 2026-12-11, Asia/Bangkok. Technical Architect / Lead Frontend.

**Final decision: DUX-01 is accepted and complete after the owner's flow approval/design selection and Architect artifact review.** The corrected findings below remain the audit trail; later visual/accessibility/native evidence is tracked separately. This document does not accept production UI or Gemini's B0 implementation.

## 1. Scope and starting point

Review the actual revision-2 source, not only its screen descriptions. Follow a single trip through comparison, route confirmation, city-scoped discovery, trip wishlist, place-linked scheduling, editing and cancellation. Exercise a second Tokyo stay, return day trips, transport and fixed bookings. Inspect all forward/back/cancel destinations and form-change event handling.

Repository HEAD remains `f2a953e716175ff381009459af2e46532d4e7863`. No applicable AGENTS.md was found in the workspace or ancestor locations. Current implementation history is unchanged. R1.1 acceptance/deferrals, ADR decisions, native/offline/security/domain contracts and the independent B0 review boundary carry forward.

## 2. Findings corrected in the design source

| Finding / concrete trigger | Revised behavior | Verification |
| --- | --- | --- |
| F01 · Enter a time/duration, then blur the field. The generic change handler rebuilt the whole screen, restoring default values. | Input captures the whole form draft. Ordinary typing/blur does not rerender. Intentional day/view changes restore all entered fields. | Event-level harness checks renderer writes, captured values and restored fields; browser keyboard/focus proof pending. |
| F02 · Open a route from Compare, inspect costs, then go back. The header always led to the idea list. | Detail retains Comparison as its return destination and keeps the selected pair. | Sequential comparison/detail/cost/back check. |
| F03 · Confirm Back to Tokyo. Overview still said the trip ended in Kyoto. | Inline confirmation discloses the changed finish place; chosen structure and Overview agree after explicit confirmation. | Boundary disclosure and resulting endpoint checked. |
| F04 · Open Tokyo discovery. Nearby-city results appeared without opting in. | City-only by default. **Include nearby day-trip places** is explicit; saving an outside place still creates no scheduled day trip. | Default/expanded result checks against BR-03.1. |
| F05 · Select Tokyo Stay 2, open a place, then schedule it. Day 1 could be preferred merely because it was last viewed. | Day assignment prefers the selected visit, while eligible days and local context remain explicit. | Stay 2 → place → day 6 checked. |
| F06 · Return from place detail to Places. City/visit selection could reset. | Local back navigation preserves city, visit, collection, query and filters. Entering Places from Plan/Overview takes the current day context. | Source navigation review and repeated-visit sequence checks. |
| F07 · Use a duplicate that was already Must-go. Reuse demoted it to Backup. | Reuse preserves existing priority and identity. | Must-go → duplicate → use existing checked. |
| F08 · Add a place activity, then need a different day/time. Only Remove existed. | **Edit day or time** edits the same activity identity. Preview excludes the original from self-overlap. Apply replaces it once; Cancel retains the original. | Move/cancel checks retain activity ID/place ID without duplication. |
| F09 · Cancel a rest/tour after previously browsing Places. A stale picker flag could return to an unrelated place. | Cancel from a non-place activity or existing-activity edit returns to Plan. A new place draft entered from Places returns to that place. | Context-specific cancellation checks. |
| F10 · Add a Tokyo activity during Nikko's outbound travel. Only the visit interval was protected. | The complete return-trip window is shown and reserved, including outward/return travel. Multiple stops reuse one destination. | Trip-window display and conflicting mother-city activity blocked. |
| F11 · Save an inter-city transport block. Plan still displayed Time not set. A later transport change could conflict with a protected tour. | Saved mode/departure/arrival are visible. Invalid same-day order, overlapping items/trips and wrong origin/destination timing are rejected without overwriting valid records. | Transport display, invalid overwrite, activity timing and protected-tour checks. |
| F12 · Choose Booking details for a fixed tour. Only the hotel fixture appeared. | Booking details includes the actual tour, fixed pickup, included stops and meal flag. The timeline offers booking details rather than a misleading ordinary Remove control. | Actual tour/pickup content and fixed-record retention checked. |
| F13 · Save an unchanged stay length. It could mark forecast incomplete and park records. | An unchanged edit is a no-op. The maximum editable nights reflects the 90-day trip bound. | No-op/retained completeness check; existing 90-day selector check retained. |
| F14 · Create a new trip or reach comparison without endpoints. Seeded wishlist and a disabled comparison action were unexplained. | New trip has an empty wishlist. Missing essentials have a direct **Set departure and end places** recovery action. Empty Saved invites Discover. | Fresh-trip state and recovery control checked. |
| F15 · Move dates with a recorded hotel, or change the reference plan's dates while Exploring. | A changed hotel-date context requires an explicit keep-original/review decision. The previous read-only plan cannot be mutated through date controls. | Required date decision, original booking retention and read-only guard checked. |
| F16 · Search without accents/common separators, or interpret a local save as a completed sync. | Local fixture search tolerates common spelling separators/accents. Applied sample changes are marked saved-on-device/pending; the prototype never simulates an unobserved server acknowledgment. | Search and pending-state checks; actual provider/sync remains outside this sample. |

These are corrections to the design prototype. They are not production bugs attributed to the native application or the B0 implementer.

## 3. Forward, back and cancel contract

| Starting point | Forward action | Back / cancel outcome | Mutation boundary |
| --- | --- | --- | --- |
| Idea list | Select any two → Compare | Back to Overview; pair retained | Selection only; no chosen plan mutation |
| Compare | Replace slot / inspect idea | Return to same pair | No estimate/plan/baseline changes from reading |
| Route detail | Use route → inline consequences | Keep exploring removes confirmation | Structure only on explicit confirmation; later changed plan uses impact |
| Discover / Saved for trip | Place detail → Must-go/Backup | Back restores city/visit/query/filter | Saving affects wishlist only; Unsave leaves scheduled visits intact |
| Plan → Add → Place picker | Choose linked place → assignment | Back restores picker; selected day intent retained | A draft creates no activity |
| Place detail | Add to a day | Cancel new place preview returns to place or original Plan entry | Apply once against current sample constraints |
| Day assignment | Choose eligible day/time/duration → Preview | Change details restores values | Place ID, visit ID and optional return-trip context kept |
| Existing flexible activity | Edit day/time → Preview | Cancel returns to unchanged original activity/day | Apply updates the same identity; no duplicate |
| Booked tour | Booking details | Back to trip | Fixed pickup is not moved/removed through generic activity editing |
| Return-day-trip setup | Existing destination or explicit new mother stay/day/window | Back to place; draft retained | No DayTripDestination is created merely by saving a place |
| Structural/date preview | Inspect impacts and required choices | Keep current / back leaves authoritative state intact | Original budget and booking details retained |
| Conflict / local discard | Fresh review or identified local-draft discard | Keep draft | No server trip/booking deletion; no old preview token applied |

For native implementation, back/keyboard behavior must preserve unsaved drafts or present a specific discard choice, and return focus/scroll to the selected day. The sample now preserves form values through its own screen/view changes; it does not prove process-death persistence or native navigation behavior.

## 4. Executed checks and explicit gaps

- **143 design-state/content assertions**, all **38 renderers**, in `node engineering/ux/prototypes/verify-review.cjs`. New checks include actual input/change event paths and a continuous compare → wishlist → schedule → edit/cancel sequence.
- Source JavaScript syntax, deterministic fragment build, bounded embedded resources and repository hygiene checks. Commands and final measurements are in [evidence](dux-01-evidence.md).
- The isolated harness uses small DOM/FormData substitutes. It is deliberately described as a design-state check; it does not execute a real browser engine, measure focus/layout, or prove native keyboard behavior.
- A direct-file browser preview was attempted. The browser tool **rejected `file:` under its URL policy**. No alternate surface or command was used to bypass that denial. The earlier localhost preview failure remains historical evidence. Browser visual/click-through checks are **NOT VERIFIED** for revision 3.
- Individual owner task metrics remain unrecorded; browser/native light/dark, narrow/large-type, focus/accessibility and device checks remain unverified. Carry them into the appropriate DUX-02–04 work; no pass is inferred from assertion count.
- Real provider search/dedup, hours/routing feasibility, DST/border/overnight/0-night cases, full impact-resolution choices, Today/Ripple/Disruption, actual expenses, vault and reminder delivery remain the explicit downstream design/engineering gates in the [coverage map](dux-01-journey-coverage.md).

## 5. Exit decision

The central planning slice has explicit forward, back, edit, cancellation and recovery paths. The owner approved that flow and selected the original presentation; the final artifact review found no DUX-01-scope blocker. **DUX-01 is accepted and complete**, as recorded in [final acceptance](dux-01-acceptance.md). Later usability sessions should test one continuous trip and record actual independent/hinted/failed outcomes; this is DUX-04 evidence, not an invented result or a reason to reopen DUX-01. DUX-05 Design-ready and production/native acceptance remain separate. No application implementation, commits, pushes, B0 acceptance or reopening of Foundation/JOB-01/R1.1 occurred.
