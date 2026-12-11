# DUX-01 — Information Architecture, Revision 3

> Final disposition, 2026-12-11: **DUX-01 ACCEPTED — COMPLETE**, using the original Monochrome Journeys revision-3 interface. [Final acceptance](dux-01-acceptance.md) supersedes earlier pending/refinement wording below. Warm and small-control studies are not selected. Later component/usability/native/Design-ready gates retain their own scope; no unreported task outcome is inferred.


2026-12-11, Asia/Bangkok. Owner: Technical Architect / Lead Frontend.

**Monochrome Journeys revision 3 and its core interaction model are owner-approved; DUX-01 is accepted and complete.** The prior findings were corrected before this final decision. This is not DUX-05 Design-ready. See the [full journey and requirement coverage](dux-01-journey-coverage.md) for the authoritative decisions and exceptions.

## 1. Navigation

Only one labeled bottom bar is present. Global: **Trips / Saved / Profile**. Within a trip: **Overview / Plan / Places / Money / More**. The header returns to the containing destination or Trips. There is no duplicated Saved section or Profile shortcut in the Trips body.

| Destination | User question | Main action |
| --- | --- | --- |
| Trips | Which trip am I working on? | Open trip / New trip |
| Overview | Where does this trip stand? | Explore ideas or continue planning |
| Route ideas | Which way should we travel? | Open any idea; select any two to compare |
| Plan | What happens on each day? | Choose day; add place/rest/tour; inspect stays/transport |
| Places | What would I like to visit? | Discover; Must-go/Backup; add to a day |
| Money | What is estimated and what is spent? | Original/current/actual distinction, incomplete/unset states |
| More | What else needs preparation? | Today, bookings/review, checklist, documents, reminders, sync |
| Global Saved | Which personal places can I reuse? | Future global collection read contract; distinct from trip wishlist |
| Profile | Which preferences/devices/privacy settings apply? | Account, language, currency, timezone; optional visa profile |

Route ideas belongs to Overview and Plan structure; it is removed from Places. Global Saved is not a route-ideas archive. More is a secondary destination, not a technical diagnostics menu.

## 2. Primary journey

```mermaid
flowchart TD
  T[Trip essentials] --> I[Many route ideas]
  I --> C[Compare any selected pair]
  C --> R[Route detail]
  I --> R
  R --> F[Inline consequences and confirmation]
  F --> P[Chosen structure and empty days]
  P --> D[Select any day by stay]
  D --> A[Add to this day]
  A --> K[Choose actual place]
  L[Places: Discover or trip wishlist] --> K
  K --> S[Choose visit, day, local time and duration]
  S --> V[Preview constraints]
  V --> P
  A --> N[Free time or fixed tour]
  N --> V
  P --> E[Structural edit]
  E --> X[Impact and explicit protected-record decisions]
  X --> P
```

A return day trip is a child of its mother stay, not a new overnight main stop. Accommodation and transport are separate system blocks. Every day remains accessible through the grouped chooser; no four-day page chunk hides later days.

## 3. Phase and authority

- Exploring permits candidate work. Opening an idea changes only viewed candidate state; it cannot change the chosen plan or original budget.
- Planning permits direct chosen-plan edits through impact preview. Editing/choosing other candidates requires an explicit Return to Exploring.
- Returning keeps the prior plan read-only, and alone causes no Needs review state. Reconfirming the identical projection resumes existing records without duplicates; a changed projection requires current impact decisions.
- Standard first confirmation creates structure only, with empty days and no fabricated dates, bookings or memberships. Known-route shortcut leaves the baseline unset. Original budget remains immutable once established; current forecasts version separately.
- Active/past boundary protection, complete/cancel/archive/restore and effective-state/clock-anchor rules remain domain-owned. A design sample cannot introduce a second lifecycle authority.

## 4. Overview and sync hierarchy

Overview shows identity/phase, dates or Dates not set, days/nights, traveler assumption, currency, start/end places, chosen route or explicit no-choice state, current estimate/original budget, actual review issues and one next action. The destination cover is subordinate to these facts. No invented readiness score.

The primary action follows the trip phase. This phase model covers the whole product; the clickable review fixture currently exercises Exploring and Planning only.

| Phase | Overview priority | Navigation consequence |
| --- | --- | --- |
| Exploring | Compare or finish route ideas | Candidate work; previous plan remains a read-only reference |
| Planning | Continue the next unfinished day or resolve a blocking preparation issue | Edit days, places, booking records and checklist; activation follows exact boundary/clock rules |
| Active | Open Today: next activity, travel buffer, fixed booking, urgent task | Today is the prominent next action, not buried only in More; structural past edits remain protected |
| Completed | Review the trip and recorded spending; retain documents | No disguised restart of execution; explicit corrections follow the domain |
| Cancelled / archived | Explain retained records and lawful restore/archive action | Read-only emphasis and exact previous-state restoration; no destructive deletion implied |

**Use the same small status component everywhere.** Normal: All changes synced. Offline: saved data available. Pending: saved on this device / waiting to sync. Conflict: draft saved / review needed. The same line opens details on every screen. More contains Offline & sync. A contextual alert is warranted only for an action the traveler must take, not for ordinary successful syncing. Per-file download readiness is separate from route availability.

## 5. Visual identity and accessibility direction

White/charcoal surfaces, one restrained apricot accent, moderate photography, rounded cards and labeled pill navigation continue the selected concept. **Wayfold** replaces the old TP proposal: two paths joining and folding forward, refined as original flat SVG with monochrome/reversed variants. Brand assets are proposals; native launchers/configuration are untouched.

Poppins is the concept typeface; native font licensing/bundling/fallback and scalable text are DUX-02 work. Essential controls target at least 44 px; dates and visit labels remain readable at narrow widths. Native evidence must include 200% type, supported device widths, screen reader/focus order, light/dark contrast, selected-day return and keyboard behavior. Static CSS inspection is not proof of those results.

## 6. Gate and engineering independence

The [screen contracts](dux-01-screen-contracts.md), [coverage map](dux-01-journey-coverage.md), [walkthrough](dux-01-task-walkthrough.md) and [evidence](dux-01-evidence.md) form the revised DUX-01 package. Overall owner acceptance and final artifact review close DUX-01. Individual uncoached task outcomes remain unrecorded and belong to the subsequent usability evidence. No DUX-05 Design-ready or implementation assignment is inferred.

R1.1 remains accepted locally at 93fdc28 with documented platform deferrals. HEAD f2a953e contains Gemini's B0 submission for independent review; this design task neither accepts it nor changes its scope. Preserve native/offline/security/domain contracts and the existing two-package UX WIP limit. Ignored Vietnamese documents stay local and unpublished.


The revision-3 [continuous planning flow audit](dux-01-flow-audit.md) records the additional corrected input/context/identity/travel/booking findings and the exact acceptance boundary. It supplements these contracts without changing production APIs or domain ownership.
