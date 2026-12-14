# DUX-03 — Detailed Screen and Interaction Specification

2026-12-14, Asia/Bangkok. **Detailed package complete.** Architect review covers the design package and synthetic interactions. The later [DUX-04 bounded round](dux-04-acceptance.md) is accepted following the owner pilot, interaction corrections and representative Android checks. Remaining participant/accessibility gates and the DUX-05 Design-ready implementation handoff retain their separate decisions.

The later [DUX-04 owner-pilot refinements](dux-04-interaction-refinements.md) supersede the place-entry steps, chosen-route identity, comparison/large-text presentation and delay completion actions where specified. They follow new explicit owner feedback and do not reopen the original concept decision.

## 1. Authority and boundaries

The selected design is **Monochrome Journeys revision 3**, with the accepted DUX-02 component adaptations. Keep the original layout, charcoal/white palette, quiet sync line, floating navigation and Wayfold identity. Use system sans-serif, essential borders from the existing quiet color, warning text in ink and opaque Saving states. Apricot stays a restrained identity/attention accent. No Warm or small-control variant is reintroduced.

This package adds design specifications and an isolated clickable sample under `engineering/ux/`. It changes no application screen, native project, dependency, API, database or release flag. It does not import or replace a production domain engine.

Read together:

- [DUX-01 acceptance](dux-01-acceptance.md), [journey coverage](dux-01-journey-coverage.md) and [existing action contracts](dux-01-screen-contracts.md).
- [DUX-02 foundations](dux-02-foundations.md) and [Android evidence and mapping limits](dux-02-android-validation.md).
- [R1.2 engineering plan](../r1-2-execute-solo-implementation-plan.md), especially execution, clock, lifecycle, sync and release boundaries.
- ADRs [002](../adr/002-mobile-native-architecture-and-local-storage.md), [004](../adr/004-sync-protocol-and-offline-engine.md), [005](../adr/005-route-time-and-money-invariants.md), [006](../adr/006-offline-security-and-private-vault-storage.md) and [008](../adr/008-map-geocoding-routing-and-fallback.md).
- [State/exception and remaining-scope matrix](dux-03-state-and-release-matrix.md), [machine screen matrix](dux-03-screen-matrix.json), [walkthrough checklist](dux-03-walkthrough.md), [evidence](dux-03-evidence.md).

Engineering status remains independent: R1.1 accepted with platform deferrals; B0 accepted at `05c6435`; the independent B1 review of `817d6bb`, `2bd7681`, `b26a31c`, `f0f1bd4` requested changes for three P2 findings. This design does not accept or fix B1. Its expected behavior explicitly disallows cross-day clipping and cross-DayTrip selection; DST containment still requires the production domain fix and conformance evidence.

## 2. Navigation and common action rules

Global navigation is **Trips / Saved / Profile**. Within a trip it is **Overview / Plan / Places / Money / More**. Show one bar at a time, retain selected trip/day/visit, and return to the originating context after apply/cancel. Do not repeat Saved/Profile in the Trips body. Places contains trip places, with no route-ideas shortcut. Overview uses the same quiet, tappable sync line as other destinations; More owns detailed recovery.

Every actionable row has a native button, visible name and directional affordance. Primary actions use the existing solid charcoal shape; secondary actions retain their existing soft surface. Do not turn all text into links. Selected state uses shape/fill plus text/semantic state. Validation names the field and recovery, without discarding other valid input. Busy is opaque, named Saving, disabled against repeat, and announced; do not fade busy like an unavailable button. Follow device text scaling and allow label wrapping; do not shrink text to retain a fixed height. Keep keyboard focus visible through the native adapter identified by DUX-02.

Back keeps an unfinished form as a draft. Cancel in a preview abandons that proposed operation, not its original records. The native batch must preserve draft and scroll context per trip/account; a deliberate draft discard names its scope and asks for confirmation. A stale preview cannot be forced through. An offline optimistic save says **Saved on this device / Waiting to sync**, never All changes synced. Implementation uses the existing authorized local projection, operation IDs and coordinator; the HTML model is not an alternative authority.

All snapshots, names, files, locations, costs, times and network conditions in this sample are synthetic. The external walkthrough selector resets the case. It is review chrome, not a proposed in-app scenario menu. R1.3 surfaces appear only in the explicitly labeled later-release case.

## 3. Screen families

### S01 — Trips, creation and Overview

Trips opens the selected trip or New trip. Creation asks for name, 1–90 days, traveler count and currency; dates can wait. Set departure/end places before fair comparison. A fresh trip has no invented booking, task, accommodation, activity, date or initial budget. The Japan sample uses a fixed JPY field; the real currency picker uses the existing supported-currency contract, with no single-option picker.

Overview shows phase, dates/unset, duration, travelers/currency, departure/end, chosen route/no route, current forecast, immutable original budget and actionable review count. Exploring leads to ideas; Planning to the day plan; Active to Today; terminal states to retained records/summary. Archive shows Restore, never Resume travel. Empty/loading/failed reads retain authorized cached content where available and label its freshness. A genuine empty trip list offers New trip; a failed read must not masquerade as an empty account.

### S02 — Route ideas, comparison, confirmation and candidate editing

N ideas remain independently stored. Compare exactly two at a time on mobile, with separate selectors to replace either slot and duplicate-selection prevention. Show ordered visits, days, travelers, group/person/person-day totals, inter-city cost, visa/document allowance, boundaries, completeness and estimate provenance. Anchor is a comparison reference; Chosen is the current TripPlan. Browsing changes neither.

Use this route expands the existing inline consequence summary, not another Review this route screen. First confirmation creates relative structure only. Known route can leave original budget unset. Same-projection confirmation resumes without duplication; changed projection previews impacts. Return to Exploring keeps the previous plan read-only and does not itself mark records Needs review.

Edit this idea opens a separate candidate form, previews changes and returns to that idea; the chosen plan stays unchanged. The interactive example edits name/first-stay nights/group estimate. Full stop/connection/cost editing uses S03 and the existing R1.1 commands; its field-level specification is in the remaining-scope matrix. Never reinterpret the sample's four ideas or first-stop form as domain limits.

### S03 — Chosen structure, dates and protected records

Structural edits show before/after days, travelers, boundaries, forecast effects and actual affected records. Each HardBooking needs one domain-valid decision: `REATTACH_IF_VALID`, `MOVE_TO_NEEDS_REVIEW`, or cancel the operation (`CANCEL_OPERATION`). Offer reattachment only where the authoritative preview validates it. The conservative sample offers separate Needs review choices per booking; it does not assert a valid reattachment from a matching label alone. Apply is disabled until all required choices are present and the preview basis is current. Preserve source booking details, all affected non-booking records and the original budget.

Materialize dates leaves relative work relative until the user supplies real dates/zones. Render each actual destination IANA timezone. A gap offers only valid alternatives with local result/offset; a fold offers first/second occurrence, offset and resulting UTC instant. FixedInstant records keep their original instant. The supplied New York gap/fold examples are explicitly separate from the Tokyo trip; the selected resolution remains visible. They demonstrate decisions, not timezone calculations. Implementations must validate containment over the entire UTC interval across a fold, not compare reversed wall endpoints.

### S04 — Day plan, day chooser and add menu

Show Day X of N, calendar/unset date, city visit, destination timezone and transfer context. Previous/Next stop at bounds. Tapping the heading opens all days grouped by visit; repeated cities retain separate visit IDs. Arrival days belong to the receiving stay, while the timeline retains pre-departure origin and post-arrival destination work. An empty day offers Add, with Place / Rest / Tour, plus separate accommodation and connection records. Exploring's retained plan and terminal trips are read-only.

Use accessible grouped lists for 90 days/30 legs; do not reduce targets or imply a four-day cap. Retain day/visit/scroll when returning from a place or preview. Deferred items have an explicit **Time not set** section on the destination day; Choose a time returns them through validation/preview into that day's timeline, rather than hiding them or inventing a start time.

### S05 — Discover, trip places and place detail

Choose city/visit, Discover or Saved for this trip, category/query, then open a real place. A fresh empty Saved view offers Discover. Must-go and Backup save trip intent only; Scheduled is computed per visit. Show identity, location, hours/unknown, typical duration, advance-booking advice, peak periods and source freshness. Provider failure offers cached saved details/manual creation; no fictitious fresh search result. Global Saved is distinct and currently has an explicit read-contract integration gate, with an ordinary unavailable state in the sample.

Schedule preserves place identity before requesting eligible day/context/time/duration. Show selected place above the form. Both Plan → Add → Place and Places → Add to a day converge here. Preview overlap/travel/hours/booking constraints and return to the selected day after apply. Red is blocking except a domain-authorized timing `KEEP_NEEDS_REVIEW`; unknown provider data stays unverified. Removing a flexible activity returns its place to Backup, never deletes the place. Deleting a HardBooking requires the dedicated booking action.

### S06 — Private places, duplicates and return day trips

Private entry asks name/city/address or coordinates and optional source; mark unverified and usable privately. Reuse exact provider ID. A similar-name/nearby match offers Use existing / Create anyway under the existing 100 m policy, with no user radius setting. Failed geocoding preserves typed fields. The sample duplicate distance is illustrative, not calculated from the typed address.

Out-of-city saving does not create a DayTripDestination. Scheduling requires existing/new return-day-trip context under the mother visit, a valid day, destination, departure/return and round-trip allowance. Keep travel-out and travel-back reserved. Reusing the destination preserves its ID. A day-trip item cannot be selected through a different day trip even if leg/day match. The destination's Backup scope has priority over the overnight city. Zero-night purposeful visit, waypoint and return day trip are distinct.

### S07 — Rest, tours, inter-city transport and accommodation

Rest has no invented place ID. A tour can have pickup, stops/meals and protected timing; the activity links to its booking record rather than a purchase flow. A connection is separate from an activity and retains local departure/arrival dates, their own zones, access/wait/change/baggage allowance and overnight rest. No hotel is silently inserted for overnight transport. Multiple lodging records may belong to one visit, with full check-in/out dates/times/address, costs/unknown, and luggage/rest gaps visible on transfer days. Preview before saving a new arrangement; this records a reservation made elsewhere and never contacts a provider.

### S08 — Today and activity execution

Today opens the saved local day quickly, with next actionable activity, protected booking/buffer, due tasks and remaining timeline. Mark as done changes execution status, not booking details; DONE and PINNED work are protected from automatic shifts. Provide a manual report action, not an R1 optimizer. Finished/skipped items remain in history; an empty remainder says there are no further activities.

Unanchored offline time after restart has a concise visible note. Today, valid saved data and offline updates remain usable. Only actions requiring an authoritative start-window check wait for reconnect. Never roll lifecycle backwards because the device wall clock changed.

### S09 — Ripple Shift and disruption recovery

Ripple starts from a remaining flexible activity and previews shifts only in that day, visit and optional day-trip scope. Show each changed interval/duration, protected records and remaining Red conflicts. Never silently clip a relative-day overflow to 23:59; block and keep the proposal. Fixed, pinned, DONE and unrelated scope remain unchanged.

Per DUX-04 owner feedback, all delay choices are reversible unsaved edits. Reset changes clears the proposal and stays here. Save changes commits once and returns to Today. Cancel changes or Back returns to Today without saving. Reset/cancel retain the latest saved timings and older pending work. An unchanged or unresolved draft cannot save. Skip affects a flexible activity's execution status and preserves history.

Each affected flexible activity has its own decision. Shorten must be positive, less than the current duration, and revalidated; Skip offers a separate Return to Backup choice; explicit timing Keep with Needs review leaves the conflict visible. A decision for one Red item cannot acknowledge another. Apply once against the current basis, or cancel without mutation.

Disruption asks Delay / Cancellation / Place closed / Bad weather, additional delay and usable location. Use supplied current location, otherwise last completed/next activity; no location means manual choice with distance unknown. Delay must actually appear in the proposed remaining schedule and apply exactly as previewed. Preserve feasible Must-go work and the next protected booking. Closure cannot be solved by shortening or Keep. Skip, defer unscheduled to another eligible day, or choose a Backup in the same scope. A changed Backup has unverified travel/hours until domain revalidation; never reuse the previous place's travel time. The sample gives a labeled synthetic Backup, with Needs review rather than fake feasibility.

### S10 — Travel change and booked-service replacement

Changing travel **to** a reservation differs from replacing the reserved transport **itself**. Ground travel compares new duration/cost against the plan and an independently entered real-time quote. Blank price stays unknown. Show check-in deadline/buffer breach separately from departure time. Retain the destination booking; an allowed timing acknowledgment leaves Needs review, with no claim of provider cancellation.

Golden review case: Taxi 15 min / 150,000 VND → Bus 40 min / 20,000 VND; quote 350,000 VND. Show +25 min, −130,000 VND versus plan, −330,000 VND versus quote and 10 min beyond the 11:30 check-in deadline for a fixed 12:00 departure. A combined shift cannot move this fixed booking. The eligible flexible combined variant is specified in the matrix, not silently simulated by the fixed-booking example.

Replacing the booked train/bus opens a separate form for replacement service, departure/arrival dates/times/zones and new buffer. Preview explicitly retains the old record separately in Needs review; require the detachment decision before apply. Recheck affected transfer-day work. Cancellation/refund with the provider is a separate user task, never an inferred external action.

### S11 — Bookings, review resolution, checklist and settings

Bookings show source dates/times, type, cost/unknown, linked target, fixed/flexible status and Needs review. Add/edit record previews before apply. An overnight record requires an explicit end date. A review record offers only validated reattachment/edit/local cancellation choices from the domain; retaining it separate does not resolve its underlying issue. Do not delete the source record when its target disappears.

Checklist supports title, TODO / IN_PROGRESS / DONE / SKIPPED, due date and note; assignment is self for R1 solo. It is independent of schedule conflicts. DONE does not create/promote a HardBooking. Stop linked future reminder requests when done/skipped. Settings allow long-travel 15–300 min and continuous activity 2–12 h, plus appropriate Yellow preferences; no preference hides Red or security errors.

### S12 — Lifecycle and boundaries

Start requires real dates/zones and the server-authorized 24-hour window; the sample's in-window condition is supplied, not derived from today's calendar. Show unavailable reason before action. Active protects actual start and cannot be archived directly. Earlier finish requires decisions for affected future HardBookings and authoritative boundary validation; a date-only comparison is insufficient in production. Complete does not mark open checklist items done. Cancel retains history and stops reminders without cancelling external bookings. Archive preserves exact previous status; Restore never reactivates Completed/Cancelled. Every consequential status action has a confirmation and a safe return.

### S13 — Offline, stale preview, lock and account

The same quiet sync line is used throughout. Details distinguish authorized cached trip data, local pending operations and per-file download state. A pending operation stays pending until actual server acknowledgment; clicking Check for updates cannot fabricate one. A 409 keeps the draft and requires a fresh authoritative preview, with decisions reconsidered. Offline cannot fetch that basis. Unrelated checklist operations remain usable. Discard identifies only that local draft and preserves accepted records/other queues. The 410/snapshot and entitlement paths are specified separately in the matrix.

Profile contains preferences, optional nationality/residence and signed-in devices. No passport number/credentials are requested in the prototype. Temporary lock hides protected content/navigation before render and preserves a valid local draft for reauthentication. Received revocation/sign-out clears account-scoped model before further rendering; warn about unsent changes before sign-out. Another offline device receives remote revocation on reconnect. No HTML state switch proves key purge, encryption, screenshot blocking or native authentication.

### S14 — Money, documents and reminders at R1.3

Money retains Original budget / Current forecast / Actual, with Not set and incomplete states. Exact input follows currency exponent and canonical minor-unit strings. FX conversion needs a supplied rate, source/date and declared rounding; unknown is not zero. Linked payment replaces the corresponding commitment portion and only excess/unplanned spending raises that fixture forecast; no double-counting or baseline rewrite. The sample demonstrates exact JPY/VND/USD including values beyond Number safety; refunds/three-decimal currency and partial allocation screens follow the matrix and existing adapters.

Documents show private metadata separately from file availability on this device. Save/download and Open saved file are distinct branches. Supported type and 10 MB limit failures preserve metadata. Label accepted-but-unscanned honestly, never Safe. The synthetic file viewer has a real Back path; no real personal file or native secure-preview claim. R1.3 reminder forms keep local date/time/zone and task link visible; permission denied leaves tasks usable, scheduling Requested is not delivery, and task/trip terminal events stop future requests. Current R1.2 More does not expose these future actions.

## 4. Implementation gate

Use this package to review interactions, not to authorize production UI integration. The next steps are owner walkthrough, DUX-04 representative usability/full native accessibility, then DUX-05 a bounded Design-ready batch with current accepted engine/sync dependencies. The B1 findings must be fixed and independently accepted before its behavior can support an implementation acceptance. No Foundation/JOB-01 rediscovery, production promotion or application changes are implied.
