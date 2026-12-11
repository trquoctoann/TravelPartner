# DUX-01 Revision 3 — End-to-End Journey and Requirement Coverage

> Final disposition, 2026-12-11: **DUX-01 ACCEPTED — COMPLETE**, using the original Monochrome Journeys revision-3 interface. [Final acceptance](dux-01-acceptance.md) supersedes earlier pending/refinement wording below. Warm and small-control studies are not selected. Later component/usability/native/Design-ready gates retain their own scope; no unreported task outcome is inferred.


Prepared 2026-12-11, Asia/Bangkok. This revision replaces the earlier shallow journey model. **DUX-01 accepted and complete following explicit owner flow approval and final selection of the original presentation.** This is not Design-ready; no individual task metric or native evidence is inferred.

## 1. The product journey

TravelPartner helps an ordinary traveler answer a sequence of practical questions:

1. **What trip am I considering?** Create a trip with a name, duration, traveler assumption and currency. Dates can wait. Set departure/end places before comparing or choosing a route.
2. **Which route suits me?** Keep several ideas, understand their total/per-person/per-day costs and missing assumptions, then choose one.
3. **How do I want to spend each day?** Find the correct day and city visit, choose actual places, leave free time, and record tours, stays and transport in their proper roles.
4. **What needs preparation or a decision?** Review bookings, checklist, entry requirements, documents and incomplete estimates. A structural edit reports actual impacts before applying.
5. **What should I do now?** Today prioritizes the next activity, travel buffer, fixed booking and immediate tasks. Manual disruption recovery preserves protected items.
6. **What did I spend and what should I retain?** Record actual spending at its release, complete the trip, then archive without confusing archive with deletion.

The small source-inspired visual vocabulary serves this journey. It does not introduce ticket sales, social feeds, hotel booking or a general tourism marketplace.

## 2. Seven owner findings and the revised decisions

| Finding | Revised interaction | Concrete review surface |
| --- | --- | --- |
| Previous logo lacks distinction | **Wayfold**: two paths merge into a folded forward mark, an abstract T, with one apricot facet. Original vector refinement replaces the TP monogram as the proposed identity. | More → App identity; vector/raster proof in `brand/` |
| Overview alone gives sync a large feature button | Every primary screen ends with the **same quiet, tappable status line**. Detailed Offline & sync belongs in More. Only an actionable conflict/failure merits a contextual alert. | Overview, Plan, Places and Money use the same status renderer |
| Only two route ideas were modeled | The list supports N ideas. Four fixtures demonstrate different durations, counts and repeated cities. Mobile compares any selected pair; replacing a slot or deselecting a card preserves all other ideas. | Route ideas → select any 2 → Compare → replace either selector |
| Review this route repeats earlier content | Remove the separate summary screen. **Use this route** expands a compact confirmation in place: day/traveler/boundary changes, baseline/forecast consequences, and what is created. A changed existing plan requires a real impact preview. | Route detail → inline confirmation; changed plan → Impact |
| Planning day navigation is unclear | A readable **Day X of N**, date/unset state and visit label; Previous/Next; tap the day header for **all days grouped by stay**. Transfer days and repeated city visits have explicit labels. | Plan → day header → grouped selector; 10-day and 90-day state checks |
| Activities have a name/time but no place selection | **Add to this day → A place → saved/discovery/manual → place detail → day/time/duration → preview → add**. The resulting item keeps place ID, visit ID and optional day-trip identity. | Plan → Add → A place; linked activity in timeline |
| Places has an unclear purpose and a route-ideas link | Places means **Discover → Must-go/Backup for this trip → schedule**. Default scope is selected city/visit. Remove route ideas from Places. Global Saved remains a separate personal collection. | Places → Discover / Saved for this trip → place → Add to a day |

## 3. Critical journey contracts

### J01 — Evaluate any number of route ideas

Each list item shows name, ordered main stops, duration, traveler assumption, group total, per-person total, per-person-per-day, and estimate completeness. Anchor and Chosen are different labels. The list is useful even before opening Compare.

Comparison is **pairwise on mobile, not a two-candidate domain limit**. Select exactly two for detailed comparison. With two already selected, unselected checkboxes are disabled and the instruction says to deselect one or clear the pair. Compare also has independent Left/Right selectors; duplicate selection is prevented. A future tablet/desktop comparison may use more columns without changing the data model. Adding/editing candidate routes continues through the existing route builder contract; the review sample's four fixtures are not a proposed product cap.

Always retain the actual denominator of each candidate. A 10-day/two-traveler estimate must not be presented as directly equivalent to an 8-day/one-traveler total. Show inter-leg transit and visa/document costs explicitly. Unknown required cost coverage is incomplete, never a cheap zero. Include origin/end assumptions, source date, FX basis and season caveats. Without nationality/residence, visa eligibility remains unassessed and points to official sources; a manually entered visa cost is not an eligibility conclusion.

### J02 — Choose or reconsider a route

Browsing ideas changes neither TripPlan nor baseline. First confirmation creates only the chosen structure and empty relative days. It does not fabricate activity, place, hotel, booking, dates or group membership.

The inline confirmation is a consequential decision, not a second route description. Standard confirmation requires complete structure/cost inputs and current server/domain validation. Known-route shortcut explicitly keeps the original budget unset. The first later confirmation of a complete estimate establishes it; subsequent current-forecast versions never replace it.

In Planning, edit the chosen structure directly through impact preview. To edit/choose alternative candidates, explicitly Return to Exploring. The previous plan becomes read-only; returning alone does not park records or mark bookings Needs review. Confirming the identical projection resumes the same plan without duplication. Confirming a changed projection previews affected records and requires the valid choices returned by the domain.

### J03 — Find any day without losing context

The Plan header always answers **which day, which date, which visit, which local timezone**. Without dates, show relative Day 1..N and Dates not set. Avoid a horizontal ribbon that hides later days, unlabeled week pagination or a grid of numbers without cities.

The all-days chooser groups by main stop/visit, with transfer day badges. Arrival days are grouped under the receiving visit, while the day timeline retains origin-before-departure and destination-after-arrival contexts. Repeated city visits are Tokyo · Stay 1 and Tokyo · Stay 2. A zero-night purposeful stop remains distinct from a waypoint or return day trip. Overnight transport owns its overnight/rest context and does not silently require a hotel.

Previous/Next stop at the boundaries. In native work, return to the selected day and preserve scroll/draft context after adding an item. Long trips use accessible grouped lists/virtualization, not tiny controls. 30-leg/90-day bounds must be enforced without losing the valid draft.

### J04 — Add a real place to the correct visit

Two equal entry points converge: **Plan → Add → A place** and **Places → place → Add to a day**. The first starts with the chosen day; the second asks for the day. Both use the same place identity and day-assignment contract.

1. Pick the relevant city/visit. Discovery is city-scoped, not a global unbounded search.
2. Choose Discover or Saved for this trip, a category and optional query. Saved includes Must-go and Backup. There are useful empty, provider-unavailable and offline-saved-data states.
3. Open a place. Show name, description, address/coordinates, typical duration, hours, peak periods, booking advice and source/freshness. Missing facts are visibly unknown; fabricated hours/prices are prohibited.
4. Save as Must-go/Backup, or schedule immediately. Saving does not create an itinerary activity. Wishlist is shared by city across repeated visits; Scheduled is computed per visit/leg.
5. Select an eligible day, context on a transfer day, local start time and duration. Keep the chosen place visible above the form. Do not replace selection with a free-text activity name.
6. Preview overlap, travel allowance, opening-hour and booking constraints. Red errors block; yellow warnings require the appropriate review/dismissal. Unknown data is not a green feasibility result.
7. Apply once against the current basis. Return to the target day and show the linked place activity. Removing a flexible activity returns its place to Backup; protected bookings require their own explicit decision.

The review sample demonstrates identity/context/overlap guards. It **does not implement opening-hours, routing-provider or complete temporal feasibility validation**. Native acceptance requires those domain-backed results.

### J05 — Private place and duplicate recovery

Create a private place using name, city, address/coordinates and optional source. It is unverified but immediately usable. Reuse exact provider identity. A nearby similar-name match, using the system's 100 m policy and accent-insensitive matching, offers **Use existing** or **Create anyway**. Do not ask ordinary users to configure a deduplication radius. Public/community publication is outside R1.

The sample duplicate distance is explicitly illustrative, not geocoded from address text. Its private-place form does not exercise actual map/reverse lookup or provider matching.

### J06 — A place outside the overnight city

An out-of-city discovery may be saved without creating a DayTripDestination. Scheduling asks to select an existing destination or create one under a specific mother leg, then select a day within that leg, travel/return allowance and feasibility review. Multiple places can belong to that destination. A return day trip never becomes another overnight main stop or changes main-stop order merely by saving.

Protect outgoing transit and fixed bookings. Border/timezone/long-travel cases require entry/visa, checklist, cost and time-budget review. Deleting the day trip preserves places in the wishlist and requires decisions on protected records. Promotion to a main stop uses structural impact preview; it is not a copy-and-paste operation. These exceptional operations are content contracts here, not all implemented by the sample.

### J07 — More than place activities

The Add chooser has **A place**, **Free time or rest**, and **A booked tour**. Rest is a real non-place activity. A composite tour has fixed pickup, child stops and meal inclusion, with protected booking semantics. Accommodation, inter-leg transport and boundary transit are system blocks, not extra flavors of a single place.

Transport comparison must eventually show door-to-door time, group/per-person cost, transfers, baggage and booking notes, with manual fallback. Multiple accommodation segments and luggage gaps need their own context. R1 has no automatic optimizer; full-day swaps/optimization remain R2.

### J08 — Change safely and recover

Structural impact sections cover boundaries, days/nights, bookings, lodging, transit, schedule, day trips, wishlist, checklist, expenses, documents, reminders, participation dates, visa/re-entry and budget. Show only affected sections expanded, with accurate counts and before/after records. Do not overwhelm an empty-plan edit with irrelevant warnings.

The sample conservatively parks existing records behind one explicit keep-for-review decision. Production must use the exact valid per-record choices from the current preview, including reattachment/removal where lawful. This simplification is a **prototype limit**, not permission to replace the domain preview with a checkbox.

Offline local save and server acknowledgment remain distinct. A stale version keeps the draft, explains what changed and requests a fresh preview. Discard confirmation identifies the local draft only. Lock/revocation hides protected data before rendering. Active past boundaries cannot be edited through a date picker. End-of-trip/archive restoration retains original lifecycle contracts.

## 4. Whole-product coverage and release boundaries

This matrix traces the complete product journey without pretending that every module is a clickable, accepted design. Existing requirements and engineering release plans govern scope when a broad BRD release label is less specific.

| Requirement family | User destination / continuity | DUX-01 revision 3 evidence | Remaining design/engineering gate |
| --- | --- | --- | --- |
| Account, privacy, devices | Global Profile; locked shell; protected vault boundary | Profile content + terminal locked screen; ADR-002/004/005/006/008 preserved | Native account/device/security states and purge evidence; no security rewrite |
| Trip creation and lifecycle | Trips → Overview → Exploring/Planning → Today → completed/archive | Required creation assumptions, unset dates, explicit phase transitions | Active/completed/cancel/archive/restore detailed task flows, R1.2 lifecycle batches |
| BR-01 route/budget comparison | Route ideas → selected comparison → inline confirmation | Four ideas, arbitrary pair selection, denominator costs, current/baseline distinction | Full route-builder forms, incomplete estimate editing, native comparison accessibility |
| Route topology / BR-ST04 | Ordered stays, connections, relative days, repeated visits, read-only prior plan | Repeated-city fixture, grouped days, resume/changed-plan branches | 0-night/waypoint/overnight/max-bound and full server impact evidence |
| BR-03 places | Places → trip wishlist → place detail → day assignment | Discover/saved/category/query; private/manual/duplicate; real place-linked draft | Provider freshness, geocoding, hours, genuine dedup result, global collection read-contract decision |
| BR-04 planning | Plan → Add; accommodation and transit separate | Place/rest/tour, visit/day/time, overlap guard, explicit day-trip draft | Normalized R1.2 execution, full preview validation, lodging segments, day-trip exceptions |
| BR-05 documents | More → Documents; attached booking references | Clear private/offline source contract, release-marked content sketch | R1.3 manual vault design and native secure preview/download; OCR later |
| BR-06 execution/disruption | More → Today; next activity/constraints/backups | Content contract linking places, backups, travel and protected bookings | R1.2 Today/Ripple/Disruption/Transport full interactive package and device proof |
| BR-07 money | Money: original/current/actual; booking commitments | Unset/incomplete states and no fake zero/variance | R1.3 actual/refund precision and entry flows; group settlement later |
| BR-08 checklist/reminders | More → Checklist / Reminders | Task/route-change continuity and release distinction | R1.2 checklist behavior; R1.3 reminder delivery/permissions. B0 does not deliver UI |
| R2 collaboration / sharing / optimizer | Future roles and module extensions; no inactive footer promises | Solo controls stay uncluttered; no votes/social/optimizer in sample | Separate R2 design and authorization; snapshot/privacy scopes retained |
| R3 discovery/price/community | Future external-source services | Freshness/manual fallback and no live availability claims | Separate programme; no new provider, spend or deployment authorized here |

## 5. Exit decision

The owner's seven findings were addressed in the revision-3 interaction model without reopening R1.1 functional acceptance. The owner approved the core flow and chose the original presentation after reviewing alternatives. Final artifact review and explicit owner instruction now close **DUX-01 as accepted and complete** at its IA/core-flow/representative-wireframe boundary. The full-product map and later detailed/native/usability obligations remain explicit. DUX-05 Design-ready is not asserted.

DUX-02 may prepare tokens/components/native feasibility in parallel within the existing WIP limit, but implementation must consume a specifically approved package. Gemini's B0 assignment and separate independent code review remain independent of this UX work.


The revision-3 [continuous planning flow audit](dux-01-flow-audit.md) records the additional corrected input/context/identity/travel/booking findings and the exact acceptance boundary. It supplements these contracts without changing production APIs or domain ownership.
