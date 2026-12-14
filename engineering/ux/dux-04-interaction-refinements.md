# DUX-04 — Owner-Pilot Interaction Corrections

2026-12-14. These refinements follow the owner's explicit U01–U05 feedback. They supersede the corresponding detailed interaction wording in DUX-03; the accepted visual concept, main palette, layout hierarchy and native/offline/security/domain contracts remain intact. No Foundation/JOB-01 discovery or production implementation is implied.

## Distinct entry intentions

```mermaid
flowchart TD
  P[Places: browse a place] --> D[Place detail]
  D --> S[Save as Must-go or Backup]
  S --> N[Saved for the trip: no day assigned]
  D --> A[Schedule a visit]
  A --> F[Choose eligible day and time]
  L[Plan: selected day and visit] --> C[Choose place: categories plus Must-go]
  C --> T[Time form: existing day retained]
  F --> V[Check identity, interval, constraints and current basis]
  T --> V
  V --> W[Ordinary valid visit: save once and return to day]
  V --> R[Conflict or consequential impact: keep form and request valid decisions]
```

**Places** is a collection/discovery entry. Save as Must-go is the primary action on place detail, with an explicit Not in your day plan state while unscheduled. Schedule a visit is a separate secondary action. A saved place shows its existing scheduled day/context when present; do not assert Not scheduled if a visit exists. Saving alone must never invent a schedule item, time or date.

**Plan** already supplies the day and visit. Add a place opens a list showing ordinary categories and an independent Must-go filter together; start from all relevant places, not only saved ones. Choosing a place opens its time/duration form directly. Display the existing day/visit as context, without asking for it again. Do not silently fall back to another day/visit if the place is ineligible. Changing day is an explicit Plan action or an explicit edit, not a consequence of selecting a place.

Use the same existing place identity, wishlist/duplicate policy, validation/preview and apply command. For an ordinary new visit with no consequential impact, keep its summary/warnings inline and use one Add to Day action; do not require another preview page. Internally generate and validate any required current preview, then apply only its lawful basis. Red, stale basis, unexpected affected records or unavailable validation keep the draft and require recovery/decisions. Unknown hours/travel stay explicitly unverified/Needs review, never green feasibility. Bookings, structure, day-trip creation and multi-item impacts retain explicit impact decisions. This is presentation/entry-context work, not a new endpoint or schedule authority. An out-of-city place still needs its valid return-day-trip destination/travel window on the selected day; a DayTrip on another day cannot be reused silently. Private/duplicate creation converges on the same selected-day form after the explicit identity decision. Transfer-day origin/destination remains exact and visible.

The full HTML design uses a contextual read-only day field plus guarded form submission. The native proof demonstrates Day 1/2 in one supplied city/visit; the complete domain/30-leg/90-day behavior is represented by the full design specification, not that limited native fixture.

## Route identity and comparison

Overview names the **actual chosen candidate**, followed by the city path. The corresponding idea says **Current route**. Checkboxes and counters say **In comparison / Add to comparison** and **Compare these 2 ideas**; avoid Selected, which the owner confused with adopting a route. An archived trip without a chosen plan shows No chosen route, never a default candidate presented as chosen. Anchor remains a comparison reference and does not replace the chosen route or original budget.

Comparison aligns each metric across the same row. Duration gets a clear label/emphasis and a factual shorter-duration summary where durations differ. The supplied scenic/direct pair is **8 days versus 7 days**; direct is shorter, without implying overall suitability. Headcount, group/per-person/per-day cost and unknown/completeness remain separate. Browsing never applies a route or changes the baseline.

## Large text and keyboard

Normal text retains the five-destination floating trip bar. At large native text, the same destinations reflow into two columns to keep each label a complete word; do not cap font scaling or shrink labels to fit. Preserve colors, selection semantics and screen position in the scrollable flow. This is an accessibility adaptation, not a new normal-layout concept. Native back/row/navigation targets use the existing pinned-stack visible-focus approach, separately from accessibility focus.

## One delay workspace

Show delay input, calculated before/after intervals, protected records, per-item choices and one final Apply on the same screen. Refresh the preview internally when input or a choice changes; no separate Preview page or Update decisions click for Ripple. Recompute from an unchanged source model, not a progressively shortened intermediate model. Invalid/incomplete input disables Apply; changed input invalidates old acknowledgments. Cancel keeps original activities. Multiple Red items still require individual lawful decisions; this does not authorize moving fixed/pinned/DONE work or forcing stale previews.

### Reversible choices and explicit completion

The final owner response accepts the broader round and identifies inconsistent delay behavior. The former Keep original schedule action immediately left the editor, while shortening only selected a draft. The native sample also omitted Skip. Replace that copy and behavior consistently in both samples.

- Start a newly opened delay editor with zero additional minutes against the currently saved day. A supplied conflict fixture can initialize its specific proposal externally.
- Choosing Shorten or Skip updates only the visible draft. Native choice buttons explicitly offer Undo shortening / Undo skip when chosen. In the full sample, the selected decision offers Undo this choice. A skipped activity is retained in day history. A fixed booking cannot be skipped or cancelled through this flow.
- Reset changes clears the delay and all choices, keeps the editor open, and leaves the currently saved day intact. It also preserves any older pending operation or previously saved adjustment.
- Save changes validates and saves once, then returns to Today with device-local pending status. Disable it for unchanged, invalid, unresolved, stale or busy proposals. Required impact/booking decisions still apply.
- Cancel changes and Back clear this unsaved editor and return to Today without a write. Navigation away clears this editor without changing already saved work. A busy save prevents cancellation or another save until it settles.

Reopening after a saved adjustment uses that updated schedule as its starting point. Reset does not restore an older itinerary. Unknown travel/opening data retain their warnings. Server-kept conflicted drafts and unrelated queued changes are handled through their existing recovery flow.

## Several pending changes

Offline & sync lists each change's understandable title, scope and state. The synthetic multi-change fixture contains a day-plan head needing review, a following travel edit waiting on that head, and an independent checklist edit waiting for acknowledgment. A conflict blocks only its aggregate/dependency chain; unrelated valid work can continue. Regenerate a current preview before applying the conflicted operation. Dependent intent stays saved and is rechecked in order. A fresh preview or local optimistic save is not server acknowledgment.

There is no in-product Load supplied stale or scenario-loading action. Cases are initialized through external review controls/deep links. Discard identifies only its local draft; other intents remain and dependent work may itself need revalidation. No Force all / overwrite latest action is offered. Three examples demonstrate list/state semantics, not a domain cap or real sync integration. Production binds the view to the existing authorized SyncStore/coordinator and assigned R1.2 sync batch using actual operation scope/dependencies/versions; do not create another client queue authority.

## Review rule

The first owner attempts exposed real task misunderstanding and are retained as unsuccessful/inconclusive where appropriate. Do not rewrite them as passes after the design changes. Record a new attempt against the revised artifact, including any prior feedback/assistance. The owner is familiar with the project, so even a successful correction retest is not a first-time-user study. If a critical confusion remains, keep this round open and refine again before DUX-05.
