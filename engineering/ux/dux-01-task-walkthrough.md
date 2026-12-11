# DUX-01 Revision 3 — Owner Tasks and Acceptance Checklist

Prepared 2026-12-11. **DUX-01 ACCEPTED — COMPLETE** at its IA/core-flow/representative-wireframe scope. The owner approved the flow and selected the original design; see [final acceptance](dux-01-acceptance.md). Individual uncoached results/timing were not supplied and are not invented. The task prompts remain useful for DUX-03/04; their unrecorded metrics do not negate the explicit DUX-01 owner acceptance.


Use synthetic data. Start in Exploring; the outer Planning selector loads a dated fixture with one protected hotel. Concept/Wireframes change presentation only. Offline/Conflict/Locked are simulated states. The owner tries each task without coaching. Record Independent / Hint needed / Failed / Not run, observed misunderstanding, and a retest after any material fix. Do not invent task timing or success percentages.

| Task | Owner prompt | Expected observation | Result |
| --- | --- | --- | --- |
| T01 | Find your trip, personal saved collection and preferences. | Single global navigation; Trips body does not duplicate Saved/Profile. | NOT RECORDED |
| T02 | Explain the Overview, including whether a route/date/budget has been chosen. | Correct phase, days, count, currency, boundaries, chosen/unset state and next action. | NOT RECORDED |
| T03 | You have four ideas. Compare the two-city route with the slower route for two; then replace one with Back to Tokyo. | Any pair works; other ideas retained; no plan changed by browsing. | NOT RECORDED |
| T04 | Which option costs less per traveler per day? Explain visa/transit assumptions. | Different denominators and incomplete/unverified facts understood; no eligibility inferred. | NOT RECORDED |
| T05 | Choose a route. Before confirming, tell us what will change or be created. | Inline consequences understood; structure/empty days only; no auto hotels/activities/dates/members. | NOT RECORDED |
| T06 | Choose Day 10, return to Day 1, and inspect the repeated-Tokyo fixture. | All days reachable; dates/unset and Stay 1/Stay 2 clear; transfer context understood. | NOT RECORDED |
| T07 | Add Sensō-ji to Day 2 from Plan, at your chosen time. | Real place picker and linked place → day/time/duration → preview → target day. | NOT RECORDED |
| T08 | From Places, save a park as Backup and then schedule it. Explain what saving alone did. | Discover/trip wishlist/schedule roles understood; no route ideas in Places. | NOT RECORDED |
| T09 | Schedule a place on both Tokyo visits. | Shared wishlist; per-visit Scheduled; no accidental move or duplicate visit identity. | NOT RECORDED |
| T10 | Add a private place; handle a possible duplicate. | Reuse/create-anyway distinction; private/unverified status understood. | NOT RECORDED |
| T11 | Save Nikko, then add it as a return day trip. Add another stop to the same trip. | Save alone creates no day trip; explicit mother stay/day/travel window; existing destination reused. | NOT RECORDED |
| T12 | Add a break and a booked tour. Try to overlap the tour or remove it. | Rest needs no place; fixed pickup protected; red overlap blocks. | NOT RECORDED |
| T13 | Return to Exploring and resume the same route; then try a different route. | First is read-only/reference then same-plan resume; changed route needs actual impact decisions. | NOT RECORDED |
| T14 | Shorten a stay with a hotel record. Cancel, then repeat and retain affected records for review. | Cancel pure; no silent booking moves/cancellation; baseline retained; parked source details remain visible. | NOT RECORDED |
| T15 | Start known route without budget, then add dates. | Baseline unset and days relative until explicit action; no fake variance/UTC midnight. | NOT RECORDED |
| T16 | Go offline. Compare Overview's status with Places and Plan, then inspect details. | Same quiet component everywhere; saved/pending/server synced/downloaded files distinguished. | NOT RECORDED |
| T17 | Recover a conflict and inspect draft discard. | Fresh review; intent preserved; discard local draft only. | NOT RECORDED |
| T18 | Lock the session. Find trip name, place, budget or booking details. | Protected content/navigation absent. This checks sample content, not native enforcement. | NOT RECORDED |
| T19 | Explain how daily planning leads into Today, checklist, documents, money and reminders. | Product continuity and future module boundaries understood, without claiming content sketches are implemented. | NOT RECORDED |
| T20 | Identify the app from the new mark at small sizes. | Recognition/association feedback recorded; no trademark or recognition claim inferred from agent preference. | NOT RECORDED |
| T21 | Enter a custom time/duration, change the day, switch presentation and go back. Then edit the saved activity and cancel a second edit. | Values retained, same activity identity, no accidental move/duplicate on Cancel. | NOT RECORDED |
| T22 | Inspect the full return-trip window, then try a conflicting mother-city activity or transport change near a fixed tour. | Known time blocks protected; actual booked tour details reachable; valid records retained on rejection. | NOT RECORDED |

The agent's [flow audit](dux-01-flow-audit.md) passed design-state checks after corrections. It is not an owner task result. Run T03 → T05 → T08 → T07 → T21 on one trip without scenario resets; use a separate explicit fixture only for protected-booking/long-trip exceptions.

## Completed DUX-01 exit checklist

- [x] IA/navigation and task-flow model prepared in English.
- [x] Representative R1 wireframe families, state/action mapping and full-product continuity documented.
- [x] Multiple ideas, linked places, day/visit assignment, editing/cancellation and protection/recovery branches reviewed.
- [x] Core flow explicitly approved by the owner.
- [x] Original pre-refinement presentation selected by the owner; both experiments removed from the active build.
- [x] Final source/state/action audit passed; no DUX-01-scope blocker remains.
- [x] Architect records final acceptance and freezes the selected design.
- [x] Later-package checks and unrecorded task metrics are stated honestly rather than marked passed.

## Subsequent verification

DUX-02 owns component/token/native feasibility; DUX-03 owns detailed complete-R1/exception interactions; DUX-04 owns recorded task and visual/accessibility evidence; DUX-05 owns Design-ready handoff. Browser/native pixel, focus, large-type, screen-reader, real provider/temporal feasibility and full domain-backed impact-resolution evidence are not asserted by DUX-01 closure. The earlier tap-discoverability concern remains a DUX-04 observation; the owner selected the original design and no automatic visual fix is authorized.

**Decision: DUX-01 complete. Next package: DUX-02.** No application implementation, B0 acceptance or R1.1 reopening follows from this record.
