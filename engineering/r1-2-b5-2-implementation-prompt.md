# R1.2-B5.2 — Planning, Route Comparison and Places Integration

> **Historical assignment snapshot — final status 2026-12-16:** B5.2 is **ACCEPTED LOCALLY at `5f69ff7`** (remediation application/test source `550f031`); B52-F1/F2/F3 CLOSED and all 24 bounded criteria PASS. See the [final independent review](r1-2-b5-2-final-review-2026-12-16.md), checklist and review register. The preparation/implementation instructions below remain the accepted assignment record; they do not automatically authorize B5.3.

2026-12-15, Asia/Bangkok. **PREPARED FOR CHATGPT SOL 6.1, EXTRA HIGH.** The owner is switching implementation from Gemini to a new ChatGPT chat. Select the requested model/reasoning setting in the client; this document does not change that setting. This is the bounded B5.2 assignment. Preparation performs no application changes, staging, commit or push. Independent acceptance remains with the Architect/Reviewer in the existing review chat.

## 1. Role, baseline and entry

Act as Lead Frontend Implementer for TravelPartner in `D:\Project\TravelPartner`. Implement **R1.2-B5.2** through verification and an English evidence handoff. Do not stop after discovery, a plan, a prototype or a component gallery. Finish **READY FOR INDEPENDENT REVIEW**, without self-accepting or starting B5.3/B5.4/B6.

The immediate accepted baseline is **`12ed703431ad7519fffc43b3785cc115dd5410e3`**. B5.1 is independently ACCEPTED LOCALLY there: last production change `6a78092`, final test source `1261f79`, B51-F1/F2 and the standalone-suite failure closed, 22/22 bounded criteria PASS. The fresh reviewer full mobile run passed 27 suites / 230 tests; type/API drift, Expo config, Hermes and exact-source CI passed. Physical native/participant certification was not part of that acceptance.

Read first:

1. This assignment and [B5.2 acceptance checklist](r1-2-b5-2-acceptance-checklist.md).
2. Local `engineering/r1-2-b5-1-final-review-2026-12-15.md`, `engineering/r1-2-b5-1-acceptance-checklist.md`, [B5.1 evidence](r1-2-b5-1-evidence.md) and [milestone plan](r1-2-execute-solo-implementation-plan.md), current disposition in the review register.
3. [DUX-05 implementation handoff](ux/dux-05-implementation-handoff.md) and [screen/action mapping](ux/dux-05-screen-mapping.json); [DUX-01 acceptance](ux/dux-01-acceptance.md), [DUX-02 foundations](ux/dux-02-foundations.md) and [tokens](ux/dux-02-tokens.json), [DUX-03 screen specifications](ux/dux-03-screen-specs.md) and [remaining-scope matrix](ux/dux-03-state-and-release-matrix.md), then [DUX-04 corrections](ux/dux-04-interaction-refinements.md).
4. Actual frozen visual/interaction sources: [DUX-01 review](ux/prototypes/dux-01-review.fragment.html), [DUX-03 review](ux/prototypes/dux-03-review.fragment.html) and their tracked JavaScript/styles. Latest DUX-04 interaction corrections and DUX-02 native system-font decisions override historical prototype wording/fonts. Rejected conversation previews are not design authority.
5. [B4 runtime contract](r1-2-b4-mobile-runtime-contract.md), actual `AppRuntimeContextValue`, accepted B1/B4 time/execution/storage adapters, current route wrappers, R1.1 editor/recovery code and their tests. Consult local B2/B3/B4 final reviews where necessary; do not restart their discovery or review.

Inspect applicable AGENTS.md in ancestors/affected directories, Git status, index and recent history before editing. Inspect changes newer than the accepted baseline before relying on this snapshot. At preparation HEAD is `12ed703`, with many existing modified/untracked reviewer/UX documents and `.vscode/`; these are intentional, not a clean-up assignment. Preserve them and ignored `docs/`/`.local/`. Several final-review/checklist/prompt records exist only in this working tree; do not assume a clean remote checkout contains them or stage them with implementation work.

Earlier acceptances remain: R1.1 `93fdc28`, JOB-01 `28be72d`, B0 `05c6435`, B1 `6e5eede`, B2 `bbbea016`, B3 `611f251`, B4 `941568808b18fafedc2821b38189eaa93aeaadbc`. ADR-007 Candidate 1 production design is settled. B4-F1–F8 are closed; one historical nonblocking R1.1 checklist P3 and existing platform deferrals remain. No Foundation/JOB-01 rediscovery or reopening of accepted DUX work.

## 2. Exact B5.2 scope

Deliver actual native application screens using authorized local data:

| Surface | Required result |
| --- | --- |
| Route ideas and comparison | Adopt the approved presentation; compare any chosen two of N ideas, with current-route identity distinct from comparison membership |
| Existing route editing/selection | Preserve all existing candidate/topology/cost/structure/materialization/transit capabilities and guarded impact flows; integrate navigation without replacing them with a smaller sample |
| Plan and day chooser | Usable day timeline and all-days chooser, grouped by exact visit/stay; selected day, transfer context and return position retained |
| Trip Places and place detail | Discover/available-source browsing, Saved for this trip, categories plus independent Must-go filter, truthful place facts/unknowns, save-only distinct from scheduling |
| Selected-day place picker | Plan's selected exact day/visit flows directly into place/time entry, including ordinary and Must-go places |
| Ordinary activity form | Current-contract single-place and ordinary free/rest blocks, inline validation and one ordinary save using B4 adapters; selected place/day remains visible |
| Private/duplicate/out-of-city continuations | Preserve and connect existing private-place, duplicate decision and lawful return-day-trip flows to the originating selected day |

The ordinary activity task includes editing/removal/pin behavior where supported by the current planning contracts and needed for a coherent existing Plan. Preserve exact server/domain semantics; do not expose execution-status or booking actions under this wording. Existing full forms that lack a Design-ready field-level redesign remain reachable with their current guarded behavior rather than being removed or newly invented.

Excluded from this assignment: interactive Today execution, Ripple/Delay/disruption/transport-switch editors, new booking/lodging/checklist/lifecycle editors, new v3 conflict-recovery editors (B5.3); integrated B5 polish/acceptance (B5.4); physical Android/security/clock/SLA/participant certification (B6); global collection persistence; expenses/refunds/Vault/reminder delivery; provider purchasing/collaboration/optimizer/community; backend/schema/domain/protocol redesign; dependency/SDK/native-map upgrades; deployment; native dark-mode/launcher rollout. Keep supported existing functions reachable while later presentation slices remain pending.

## 3. Frozen presentation contract

Use **Monochrome Journeys revision 3**, with accepted DUX-02 and DUX-04 corrections, and the shared B5.1 tokens/theme/primitives. Retain the approved normal layout, charcoal/white palette, restrained apricot Wayfold accent, rounded surfaces, pill actions and floating labeled navigation. No Warm Journeys, small-control experiment, new logo, new theme or new dashboard concept.

Normal trip navigation remains Overview / Plan / Places / Money / More, one navigation bar at a time. Large text reflows the same destinations into the accepted two-column arrangement. Preserve Android Back, deep links, safe areas and originating trip/day/visit/scroll context. Do not regress the accepted Overview hierarchy, own-boundary local dates, quiet sync line or read-only Today/Money.

Use the current system sans-serif implementation, scalable text and >=48dp non-overlapping actionable bounds. Check 360/407dp at scales 1 / 1.45 / 2. Keep complete human labels, opaque named busy state, clear unavailable reasons, neutral pressed feedback, visible hardware-focus styling and associated field errors. Preserve component/field identity and input across live reflow. No font cap, fixed-height clipping or adaptive-key form remount.

Use English product copy and engineering artifacts, preserving Unicode user/place content. Synthetic itinerary/photography/provider facts from prototypes are illustrative only; use actual data or an existing-palette neutral/unknown state.

## 4. Route comparison and adoption

Keep N independently stored ideas; mobile comparison contains exactly two distinct ideas at a time. Adding a third explicitly asks which comparison slot to replace; do not silently remove an idea, adopt a route or change the plan. Back retains pair and list position. Distinguish **Current route**, **In comparison**, **Add to comparison** and **Compare these 2 ideas**. Do not use ambiguous Selected for both states. Anchor is a comparison reference, not the chosen plan.

Resolve current identity from the actual plan's `source_candidate_route_id` and authorized candidate data. Missing/unavailable identity never becomes the first/default/anchor route. Candidate edits do not silently alter the chosen plan. Overview and Route ideas remain consistent after authorized revisions.

Align duration, ordered visits, travelers, group/person/person-day costs, inter-city cost, allowances, boundaries, estimate provenance and completeness across comparison rows where those fields exist. Show a factual shorter-duration summary only where supported; unknown is not zero, and lower duration is not a suitability recommendation. Keep canonical currency/minor-unit/rate rules and original-budget immutability.

**Use this route** uses the accepted inline consequence summary and real current command, not an extra redundant Review this route page. Browsing/comparing/canceling is zero-write. First confirmation, same-projection resume, changed-projection impact decisions, return-to-Exploring and structural/materialization operations retain existing domain contracts, protected records and stale-basis guards.

## 5. Day planning and identity

Show Day X of N, date/unset state, city visit, destination timezone and transfer context. Previous/Next stop at bounds. The day heading opens all days grouped by visit, supporting the actual 90-day/30-leg domain bounds without tiny targets or hard-coded prototype limits. Repeated same-city visits remain separate identities.

Carry exact trip/plan/`leg_key`, day index, transfer side, optional exact DayTrip ID and current source basis through picker/form/return. A city label does not identify a visit. Arrival/transfer days retain origin/destination context. Do not substitute another visit/day when a place is ineligible. Explicit day change is distinct from selecting a place.

Read normalized schedule authority through accepted B4 adapters after v3 bootstrap. Do not revive legacy embedded schedule arrays as a competing authority. Preserve relative-day null-UTC semantics, exact seconds and source time basis. Distinguish loading/error/offline cached data, bootstrap-required, empty day, read-only retained Exploring plan and terminal trip states. Deferred/time-not-set records remain visible in their lawful day section and enter validation when timed.

## 6. Places, save-only and one ordinary save

Places uses existing authorized wishlist/private/catalog/provider sources. If a discovery capability is unavailable, show truthful cached/manual recovery; do not add a provider or fabricate live results. Categories and an independent Must-go filter coexist. Show actual place identity, source freshness, hours/unknown and other supplied facts. Do not place a route-ideas shortcut in Places or invent global personal collection authority.

Place detail **Save as Must-go/Backup** updates trip intent only. Save-only creates no schedule item, day, time or date. Show **Saved for this trip / Not in your day plan** when actually unscheduled, and actual existing scheduled visits where present. Saved intent and scheduled visits are independent dimensions.

From **Plan → Add a place**, retain the selected day/visit. Choosing a place opens its time/duration form directly, with place and day visible; do not ask for the same day again. From **Places → Schedule a visit**, ask for a lawful eligible day/context before converging on the same form. Preserve return context after save, cancel, private creation or duplicate choice.

An ordinary valid visit uses one **Add to Day N** action after inline interval/constraint review. Use the accepted B4 create/update/delete/pin adapters as appropriate, including `queueScheduleItemCreateLocalFirst`; inspect exact signatures and canonical enums before use. Internally obtain/revalidate any required current evaluation/preview and obey adapter transaction guards. One user action is not permission to bypass preview/domain validation or implement a new endpoint.

Unresolved Red, unavailable validation, stale basis or unexpected consequential/multi-record impact retains the form and requires lawful recovery/explicit decisions. Unknown hours/travel remains unverified, not green feasibility. Only a domain-authorized decision may keep timing with Needs review. Booking, structural and new return-day-trip impacts retain their existing explicit decision flows.

Out-of-city scheduling requires the lawful selected-day return-day-trip destination, travel window and exact DayTrip identity. Do not reuse another day's or another DayTrip's context even when city/leg/day labels match. Private/duplicate creation follows existing identity/distance policy and pending-place dependencies; it converges back to the same form. Removing a flexible visit follows accepted return-to-Backup effects without deleting the place or implementing non-atomic follow-up writes. Fixed bookings retain their dedicated protection/action paths.

Keep exact seconds, RELATIVE_DAY/FIXED_LOCAL/FIXED_INSTANT semantics, boundary IANA zones, TZDB provenance, DST gap/fold choices and whole-interval containment. Keep canonical minor-unit strings and currency exponents; formatted rounding never rewrites stored values. Do not fabricate UTC, rates, durations, dates or unknown-as-zero totals.

## 7. Runtime, races, offline and security

Compose through existing typed runtime/store/clock/queue seams. No direct screen SQL/API authority, duplicate cache, parallel queue, AsyncStorage product state, prototype state imports, protocol/fingerprint changes or screen-owned lifecycle machine. Local-first saves remain atomic coordinator-owned operations; repeated presses create one logical save. Reads/navigation/filtering/comparison/cancel create no domain operation.

Bind loads, candidate pairs, selection, validation and save to active account/session/trip/visit/day and the relevant source revision. Discard late results after context/source changes, lock, revocation or navigation; handle actual typed stale/access errors. Never apply a stale validation response to a newer place/day/time. Keep an editable failed draft without presenting stale content as current.

Temporary lock hides content/navigation immediately, including while saving, and preserves lawful account draft for reauthentication. Security lock is not ordinary user cancellation. Account switch/revocation/sign-out follows existing purge and draft cleanup; no cross-account leakage. Keep sensitive notes, credentials, provider payloads and complete drafts out of route parameters/logs/error metadata. IDs and bounded return intent may be parameters.

One quiet pressable sync line uses actual offline/pending/conflict/failure/ACK state. A successful local transaction says Saved on this device / Waiting to sync. Existing 409/410/426 recovery, dependencies, crypto erase and old v1/v2 queue fingerprints remain intact; no generic force apply, fresh-preview-as-ACK or new v3 recovery editor. Preserve unrelated valid work while one dependency chain is conflicted.

## 8. Implementation and verification

Create `engineering/r1-2-b5-2-mapping.md` before dependent code: exact current/proposed routes, component reuse, data/read/write ownership, source/return context, ordinary-versus-impact flow and all preserved legacy capabilities. Then deliver coherent stages: comparison; Plan/day chooser; Places/picker/ordinary form; regression/evidence. Missing genuine authority must be documented precisely while independent scope continues; do not invent it or stop for routine frontend choices.

Use the [checklist](r1-2-b5-2-acceptance-checklist.md) as the acceptance contract. Add meaningful production-route/AppProviders/real SQLite integration journeys in proportion to the new mutations. Mocks may control I/O/timing, but mocked callbacks alone are not proof of saved queue/store effects. Cover three-plus ideas and slot replacement; zero-write comparison/cancel; chosen-route identity; all-days/repeated-city/transfer scope; save-only versus scheduled; both entry paths; private/duplicate/out-of-city continuation; one-save/repeat protection; failed/stale/lock/account drafts; real pending state; time/precision/exact-money and live layout behavior.

Run current locked checks from `apps/mobile`:

```text
node node_modules/typescript/bin/tsc --noEmit
node scripts/generate-api-types.mjs --check
node node_modules/jest/bin/jest.js --watchAll=false --runInBand
node node_modules/expo/bin/cli config --json
node scripts/check-android-bundle.mjs
```

Run relevant operational-handoff document tests, repository hygiene and whitespace checks from root. Preserve B1/B4/R1.1/B5.1 regression assertions, including attachment-scoped sync cleanup and loaded/idle settling checks. Report every failed run/rerun honestly; do not suppress warnings, weaken assertions or call an isolated pass a full-suite pass. Broader backend/PostgreSQL/native/device checks are not required solely for this frontend slice unless the actual diff creates a justified dependency.

Compare actual production-screen source/host render hierarchy with frozen references at normal and large text, recording exact states and source. Explicitly distinguish source/host, bundle/config, CI, native compile, physical pixel/IME and participant evidence. Full product-native certification remains B6; do not require a phone or build a separate proof app merely to finish B5.2.

## 9. Evidence, Git and stopping point

Create `engineering/r1-2-b5-2-evidence.md` mapping every checklist row to actual source/routes/tests, exact commands/cwd/counts, presentation comparisons, failed/rerun history, source-matched CI if available, fresh versus reused evidence, changes/boundaries and remaining B5.3/B5.4/B6 gates. Produce clean-checkout-safe links. Cite untracked local reviewer documents as code paths unless separately included with authorization. Do not mark the independent checklist accepted yourself.

Follow existing documented Git authorizations and repo-local identity/engineering constraints; do not expand them or invent permission. Where verified-stage commits/push are already authorized, use focused Conventional Commits, explicit B5.2-owned paths, inspect the index and push normally to the authorized target. Otherwise leave a verified reviewable diff and report Git state. No blanket stage, history rewrite, forced push or fabricated commit/test/CI/timestamp evidence. Entry reviewer/UX/user files, `.vscode/`, this prepared assignment/checklist and prior reviews are not yours to sweep into implementation commits. Ignored Vietnamese documents under `docs/` and local probes under `.local/` must never be committed or pushed.

Finish **READY FOR INDEPENDENT REVIEW — R1.2-B5.2**, with exact base/HEAD, ordered own commits or uncommitted diff, preserved entry changes, evidence/checklist coverage, validation failures/limitations and remaining gates. The existing Architect/Reviewer chat will inspect the submitted work independently. Do not self-accept, implement later slices automatically, change the chosen concept or declare all B5/R1.2 complete.
