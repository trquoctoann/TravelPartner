# DUX-05 — Historical First UI Slice Assignment Template

> Current batch decisions are indexed in the [review register](../review-register.md). This template remains historical; B5.1 and B5.2 are accepted as of 2026-12-16; B5.3 requires its own bounded assignment.

Prepared 2026-12-14. **HISTORICAL TEMPLATE — superseded for execution on 2026-12-15.** The owner requested the formal B5.1 implementation prompt after B4 acceptance at `9415688`. Use current `engineering/r1-2-b5-1-implementation-prompt.md` and `engineering/r1-2-b5-1-acceptance-checklist.md` (prepared local assignment files). They record accepted B2/B3/B4 provenance, concrete current runtime APIs, scope and review criteria. The original template below is retained as handoff history, not a second active prompt. Preparing the current assignment does not claim Gemini has received or implemented it.

```text
Act as Lead Frontend Implementer for TravelPartner in D:\Project\TravelPartner.

Implement only B5.1, the first presentation slice of the existing R1.2-B5 batch.
The Architect retains independent acceptance authority. Do not self-accept or
start B5.2/B6.

Read applicable AGENTS.md, Git status/history and the current engineering plan.
Preserve other agents' working changes and local owner files. Read in order:
- engineering/ux/dux-05-implementation-handoff.md
- engineering/ux/dux-05-screen-mapping.json
- engineering/ux/dux-05-acceptance-checklist.md
- engineering/ux/dux-04-interaction-refinements.md
- engineering/ux/dux-02-foundations.md and dux-02-tokens.json
- accepted B2/B3/B4 evidence and final generated contracts.

Entry: B2, B3 and B4 independently accepted, with their exact commits recorded.
B1 is accepted at 6e5eede. DUX-04 is accepted and committed at 5244034.
Do not restart Foundation/JOB-01, reopen the selected concept or use an
unreviewed server/Sync v3 draft as an accepted interface.

Keep Monochrome Journeys revision 3, system fonts, original geometry/hierarchy,
charcoal/white palette and restrained canonical Wayfold identity. No Warm,
small-control variant, remote font, SDK/library upgrade, provider/map work or
global native dark-mode/launcher change.

Deliver sequentially:
1. Map accepted semantic roles into the single shared tokens/theme seam.
   Adapt ScalablePrimitives, shared state presentation and sync status centrally.
   Busy actions remain opaque, single-flight and named Saving; unavailable
   actions explain recovery; preserve pressed and visible focus states.
   Keep >=48dp targets, adaptive layout and scaling through 200%.
   Verify authentication/lock/error/legacy consumers before continuing.
2. Restyle Trips and creation using current runtime and local-first operations.
   No duplicate Saved/Profile body entries; no loss of valid input or creation
   fields. Creation/cancel/Back remain distinct with zero unwanted writes.
3. Implement Overview at the existing trip detail route with current chosen
   route name/path, phase, dates or unset, duration, travelers/currency,
   boundaries, real baseline/forecast completeness and review state.
   Keep metadata editing reachable as a separate task; do not remove fields.
   Supply a read-only Today continuation from the accepted B4 timeline for the
   Active primary action, without lifecycle writes. Its interactive execution
   editors belong to B5.3 and are not exposed as inert buttons in this slice.
   No chosen route means no default candidate masquerading as chosen.
4. Wire the accepted five-destination trip shell, safe areas and large-font
   two-column reflow. Existing Plan/Places/Explore/compare/deep links stay usable
   even while their detailed presentation awaits B5.2. Supply a read-only Money
   summary from actual budget projections and More links to available functions
   and sync details. Do not enable expenses/reminder/Vault/future features.
   Every visible navigation target must work or show its specified unavailable
   explanation; no blank/stub screen or fake list. Global Saved has no accepted
   collection source: retain the explicit explanation and trip-Places recovery.
   Profile/device access uses current account/session contracts only.
5. Use one quiet sync line on every migrated screen, derived from real runtime
   state, opening the existing recovery/detail path. No Overview-only oversized
   Offline & sync button; no fabricated acknowledgment or separate retry loop.

Use app route wrappers -> feature screens -> typed runtime -> authorized local
overlays/queue. No screen-owned SQL/API data authority, new persistence engine,
manual queue mutation, lifecycle clock or provider facts. Preserve current auth,
scope revocation, SQLCipher, key purge, pending pre-images and v1/v2 replay.
Keep personal payloads out of routes/logs. English artifacts and product copy.

Use meaningful RNTL journeys for creation/return/metadata preservation,
navigation, quiet sync, actual pending/conflict and lock-before-content.
Cover all seven action states, safe-area/keyboard and live 1/1.45/2 text at
360/407dp. Do not certify Android glyphs or TalkBack from mocked measurements.
Run mobile typecheck, full Jest with no new act warnings, existing font/layout,
router/auth/Sync tests, generated-contract checks, Android Hermes export,
repository hygiene and diff checks. Retain the existing T1 warning provenance;
do not hide failures by changing assertions/timeouts. Run backend checks only
if the actual diff requires them.

Publish English B5.1 evidence with exact paths/commits/commands/results,
current-versus-reused checks and open integration/device limits. Map each
requirement to a check, not a screenshot count. Independent review decides
acceptance. No automatic production rollout or claim that all B5 is done.
Keep docs/, .local/, .vscode/ and unrelated work excluded from commits.
Commit/push only under the explicit assignment authorization.
```

After B5.1 acceptance, assign B5.2 against the same handoff and actual B4 adapters. The template intentionally does not merge planning/execution integration into this first presentation slice.
