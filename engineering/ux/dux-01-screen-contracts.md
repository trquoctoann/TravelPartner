# DUX-01 — Screen and Action Contracts, Revision 3

> Final disposition, 2026-12-11: **DUX-01 ACCEPTED — COMPLETE**, using the original Monochrome Journeys revision-3 interface. [Final acceptance](dux-01-acceptance.md) supersedes earlier pending/refinement wording below. Warm and small-control studies are not selected. Later component/usability/native/Design-ready gates retain their own scope; no unreported task outcome is inferred.


2026-12-11. Authoritative journey details: [coverage and decisions](dux-01-journey-coverage.md). These are design contracts, not new backend/API contracts. All prototype copy is English and data is synthetic.

## 1. Screen families and transitions

| Family | Required visible content | Main transitions / guard |
| --- | --- | --- |
| Trips / creation | Trip name, duration, travelers, currency; optional date | Create → essentials → Overview. No duplicate Saved/Profile body links. |
| Overview | Phase, dates/unset, duration, travelers/currency, boundaries, chosen route/no choice, forecast/baseline, review items | Continue planning or Explore ideas. One uniform quiet sync line. |
| Candidate list/detail | N items; topology, assumptions, cost completeness, Anchor vs Chosen | Any pair → Compare. Open/read never changes chosen plan. |
| Comparison | Independent pair selectors, days/headcount, group/person/person-day, transit, visa, source basis, boundaries | Swap either slot; open detail. Incomplete required inputs prohibit standard finalization. |
| Inline confirmation | Actual changes to duration/headcount/boundaries, budget consequences, created/retained records | Confirm structure; known-route shortcut; same-plan resume; changed existing plan → Impact. No redundant Review this route page. |
| Plan / all-days chooser | Day X of N, calendar/unset, city/visit/timezone; grouped days; transfer context | Previous/Next/choose any day. Read-only prior plan during Exploring. |
| Add / place picker | Place, rest or fixed tour; city-scoped discovery/saved/manual | Pick a real place before time entry; keep identity and selected-day intent. |
| Places / detail | Discover vs Saved for trip, Must-go/Backup, city/visit, facts/source/freshness | Save does not schedule; Add → eligible day/time. No route-ideas shortcut. |
| Private / duplicate | Private unverified status, source/location; possible match | Use existing or create anyway; no public publication. |
| Day assignment / preview | Linked place, target day/visit, local time/duration, actual constraints | Apply only valid current preview; red errors cannot be dismissed. Unknown travel/hours are unverified. |
| Return day trip | Existing/new destination, mother visit, eligible day, round-trip allowance | Saving alone creates nothing; protect outgoing transit and fixed bookings. |
| Tour/rest/stay/transport | Non-place rest; fixed tour pickup/stops/meals; separate stay/connection blocks | No fake place for rest; no implied external booking; protected records need explicit choices. |
| Structural impact | Before/after changes, actual affected records, per-record choices | Cancel is pure. Apply requires latest basis and all required decisions. Original baseline/booking details retained. |
| Money | Original vs current vs actual, unset/incomplete, source/FX/unit basis | No zero baseline or false variance; no double-counting booking commitments. |
| More / secondary modules | Today, review, checklist, vault, reminders, sync | Release boundaries visible in the review package; do not expose developer batch names in shipped user flows. |
| Recovery/security | Pending, conflict, expiration, locked/revoked state | Draft preservation/repreview; discard local-only; hide protected data before render. |

## 2. Existing mapping retained

The following mapping was checked in the prior source audit and retained. This revision does not add/change endpoints or command shapes. Reconfirm the exact live contract in the assigned implementation batch, especially future R1.2 execution and global Saved capabilities.

| User action | Existing contract / owner | UX obligation |
| --- | --- | --- |
| Open Trips / Overview | `GET /api/v1/trips`, `GET /api/v1/trips/{trip_id}`; authorized local `SyncStore` projection first | Preserve current trip context and pending overlay; no new client authority |
| Create/edit basic trip | `trip.create`, `trip.update` | Normal labels for name/currency/travelers; reject invalid typed input without losing valid fields |
| List route ideas | `GET /api/v1/trips/{trip_id}/routes` (`listCandidateRoutes`) | Explicit list screen; reading never changes lifecycle or current plan |
| Route metadata/stay/connection/day-trip/cost | `route.create`, `route.update_meta`, `route.stop.update_details`, `route.transit.upsert`, `route.day_trip.upsert`, `route.cost_line.upsert/remove` | Focused forms; keep route revision and local draft; one complete source of estimate semantics |
| Set comparison anchor | `route.set_anchor` | Anchor label is independent of chosen route and budget baseline |
| Preview candidate structure | `POST /api/v1/trips/{trip_id}/routes/{route_id}/structure/preview` → `route.structure.apply` | Preview pure; explicit hard-booking decisions when applicable; preserve independent route drafts |
| Compare candidates | `GET /api/v1/trips/{trip_id}/routes/comparison` (`compareCandidateRoutes`) | Pair selection; retain each route's traveler/day denominator |
| Standard confirmation | `trip.finalize_route` | Completeness, current versions and impact choices; no silent replacement of initial baseline |
| Known route | `trip.start_known_route` | Explicit shortcut; original budget can be Not set |
| Return to Exploring | `trip.return_to_exploring` | Planning only; prior plan retained read-only; reservations do not become Needs review solely from returning |
| Open chosen plan | `GET /api/v1/trips/{trip_id}/plan` | Show relative days until dates exist; preserve chosen plan separately from viewed candidate |
| Preview chosen structure | `POST /api/v1/trips/{trip_id}/structure/preview` → `plan.structure.apply` | Existing HardBooking decisions; all required decisions before apply; no partial mutation |
| Preview/apply calendar dates | `POST /api/v1/trips/{trip_id}/dates/materialize/preview` → `plan.dates.materialize` | Actual destination zones, DST choices, UTC fixed-instant protection; sample only demonstrates the simple no-booking case |
| Read/update estimate | `GET /api/v1/trips/{trip_id}/budget`, `budget.estimate.upsert` | Money adapter canonical minor-unit strings; source/FX provenance; no float authority |
| Establish initial baseline | `budget.confirm_initial_baseline` | First complete estimate confirmation; cannot silently replace an already set baseline |
| Trip places/manual entry | `GET /api/v1/trips/{trip_id}/wishlist`, `GET /api/v1/places/search`, `POST /api/v1/places/reverse`; `place.create_manual`, `wishlist.upsert/remove/override_hours` | Manual offline fallback, 100m duplicate decision, visit/leg context; saved ≠ scheduled |
| Read sync / recover expired cursor | `GET /api/v1/sync/changes`, `POST /api/v1/sync/snapshot` through existing coordinator | Commit-safe cursor, local snapshot swap, preserved pending operation and dependent-op boundaries |
| Resolve stale preview | Existing local conflict/repreview flow; fresh server preview before resubmit | No “apply old token anyway”; discard means identified local draft only, with explicit confirmation |
| Account/device screens | Existing account/session APIs and ADR-006 gates | No credentials in prototype; terminal lock precedes cache rendering, owner unlock preserves valid drafts |
| Day activity/booking/Today/Needs review resolution | R1.2 proposed contracts in the implementation plan | Future UI only; `schedule.item.*`, `booking.*`, `needs_review.resolve`, etc. require their assigned backend/sync batches |


## 3. State and exception contracts

**Topology:** N main stops require N−1 connections. Repeated nonadjacent cities retain different visit identities; adjacent identical cities merge. Purposeful 0-night stop, connection waypoint and nested return day trip have different meanings. Day and night contexts are unique; overnight transport must not acquire an invented hotel night. Enforce 30 legs/90 days and relevant item caps while preserving valid input.

**Place assignment:** Trip wishlist shares a city across visits; Scheduled is leg-specific. A saved place can be assigned on both visits. A flexible activity removal returns it to Backup. Private places are immediately usable but unverified. Real source-ID dedup and nearby accent-insensitive matching use the current system policy, not user settings. The prototype's search and duplicate examples are local fixtures.

**Time:** Relative days remain relative until explicit date materialization. Show actual destination IANA zones. Dates alone do not imply UTC midnight. A daylight-saving gap explains that the local time does not exist and offers domain-valid alternatives. A fold distinguishes first/second occurrence with offsets and resulting instants. Fixed-instant bookings retain instants. Transfer-day origin/destination and overnight rest contexts must be explicit; manual time fields do not override current domain validation.

**Constraints:** Opening-hours/overlap/impossible travel/hard-booking encroachment are red blocking errors. Peak periods/long travel/dense days are yellow only where dismissible under the requirement. R1 supports manual placement and previews; R2 optimization must not appear as a functioning R1 control. Unknown hours/travel source must never be presented as a successful feasibility check.

**Impact:** Cover trip boundaries, days/nights, booking, lodging, transit, schedule, day trip, wishlist, checklist, expense, document, reminder, participation dates, visa/re-entry and forecast when affected. Provide actual before/after records and valid decisions. Cancellation changes nothing. Returning to Exploring by itself changes neither protected records nor Needs review. Same-plan resume does not duplicate items.

**Money:** Show ordinary decimal currency entry such as USD 125.50 and three-decimal currency examples in later detailed forms. Canonical precision/sign/refund/maximum rules and exact conversion remain in the existing adapters; the sample's JavaScript display arithmetic is not a domain money implementation. Show source currency, trip currency, FX date/source and manual/estimated status. Baseline unset means Not set, not 0; incomplete forecast identifies missing cost categories. Actual/refund entry belongs to R1.3.

**Offline and security:** Authorized local projection first, with pending overlays and exactly the same quiet status on primary destinations. Saved data, downloaded files and acknowledged sync are separate facts. Retain draft/dependent-op intent through conflict/410 recovery and permission checks. Discard only an identified local draft. Terminal lock or revoked scope hides content/navigation immediately, then follows current purge/auth flow. A mock screen does not prove SQLCipher, FLAG_SECURE or key/session enforcement.

## 4. Prototype boundary

38 renderers illustrate the critical planning slice and secondary content sketches. The sample is not the entire R1 UI, native implementation or a second repository architecture. It demonstrates any-pair comparison, day/visit selection, actual linked place drafts, rest/tour, private/duplicate, explicit return day trips, inline confirmation and safe sample impact handling.

The sample uses one all-day timezone (Asia/Tokyo), local fixture search, illustrative cost/manual facts, a simple overlap rule and conservative parking for changed structures. It does not calculate real routes/opening-hours feasibility, server preview versions, provider dedup, native auth/sync, every structural operation, Today/Ripple/Disruption, document delivery or actual expense/reminder flows. These are specified in the [coverage map](dux-01-journey-coverage.md) and remain assigned design/engineering gates. No disabled future feature is presented as production-ready.


The revision-3 [continuous planning flow audit](dux-01-flow-audit.md) records the additional corrected input/context/identity/travel/booking findings and the exact acceptance boundary. It supplements these contracts without changing production APIs or domain ownership.
