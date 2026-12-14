# DUX-05 — Design Handoff Evidence and Decision

2026-12-14, Asia/Bangkok. **Bounded handoff accepted by Architect.** The owner's existing concept/flow selection and DUX-04 broader approval remain the design authority. This task adds implementation artifacts in English; it changes no application, native project, dependency, API, database, queue, provider or security behavior.

## Provenance and completed commits

- `d47dc65`: completed independent B1 acceptance records, prepared bounded B2 assignment/checklist and current milestone status. Six explicit engineering paths, no application files.
- `52440341e8e523dc5ced6928e8faaf71754c5146`: DUX-04 source/interaction refinements, isolated proofs, owner-pilot evidence and acceptance. Twenty-six explicit UX paths. No ignored raw/device artifacts or Vietnamese working documents.
- Production mapping was inspected against accepted source `6e5eede`, unchanged by those documentation/proof commits. Gemini's concurrent B2 changes are preserved and unreviewed. During this work Gemini added `ebcd7cec298f319dac24734bcfc532e62c44d11f` (migration/contract stage, 16 files). Its path list was inspected and contains no mobile changes. That provenance check does not review or accept B2. Its Sync v3 draft and execution backend are not used as accepted integration evidence.

Both commits use the existing local Git identity and Conventional Commits. Neither was pushed in this task. The index was checked empty before each explicit path set; staged path equality and whitespace checks passed before commit. No blanket staging, history rewrite or application mutation occurred.

## Source audit and concrete decisions

| Actual source finding | Handoff decision |
| --- | --- |
| `shared/ui/tokens.ts` still has the blue primary/grey background; `theme.ts` adapts that one dictionary into Paper | One semantic migration with all-consumer regression, rather than an assumed already-applied design |
| `ScalablePrimitives.tsx` uses opacity for disabled/loading and press; 44dp input/action minima; no proven shared focus adapter | Explicit busy/unavailable separation, neutral pressed pairs, >=48dp measured targets, error/focus implementation obligations |
| `AdaptiveScreenContainer` remounts by adaptive layout key; stateful input components can remount if defined inside render | Account-scoped screen state and stable component identity must survive font/width/layout changes; actual IME remains a device observation |
| Current sync badge is non-pressable; current conflict screen dispatches existing structural/materialization recovery | Shared quiet interactive line and generalized B4 per-change adapters; no UI-owned queue or fallback to the wrong recovery family |
| Current runtime has real R1.1 local overlay/read/write actions, but no accepted B4 execution adapters | Existing/proposed paths and unimplemented adapter gates are explicit |
| B1 Ripple/Disruption `SKIP_TO_BACKUP` sets SKIPPED and UNSCHEDULED; the proof kept a visible history item | Production upcoming/history projection and actual Backup effects specified; no delete or premature standalone status command |
| The older detailed checklist sketch says TODO; milestone command vocabulary says NOT_STARTED | User-facing Not started maps to NOT_STARTED; no new wire enum |
| Frozen prototype and DUX-04 have narrower synthetic scope than accepted R1.1 native features | Preserve advanced native editors, deep links and guards; list HELD S-only/later-release designs rather than claim all screens ready |

The [handoff](dux-05-implementation-handoff.md), [machine mapping](dux-05-screen-mapping.json), [first-slice prompt](dux-05-first-ui-slice-prompt.md) and [checklist](dux-05-acceptance-checklist.md) make these decisions concrete. No new visual artifact or concept revision was generated.

## Verification

At entry, the unchanged accepted sample was checked again:

| Check | Actual result / evidence scope |
| --- | --- |
| `node engineering/ux/prototypes/verify-dux04.cjs` | PASS, 968 assertions. Source/JSDOM only |
| `node engineering/ux/prototypes/verify-dux03.cjs` | PASS, 1,220 assertions / 78 renderers / 12 synthetic tasks / 334,147 bytes / zero runtime errors |
| Repository hygiene guard | PASS; ignored docs/raw projects and unrelated work excluded |
| Explicit staged-path/whitespace checks for the two completed commits | PASS; index empty afterward |

DUX-05 validation is **PASS**: the mapping parses with 13 unique screen families (11 READY core, 2 HELD) and 19 unique/referenced action contracts. All 39 mapped existing-file references resolve. The initial changed-UX document pass checked 76 local links with none missing. The final pass, including the milestone index, checked **108 local links**, JSON identities/references, exact B2/B3/B4/assignment prerequisites, unchanged prototype/mirror and proof hashes, engineering-only scope of the two completed commits and empty staging. Repository hygiene and whitespace checks also pass. These are document/source checks, not a new participant, device, API or application test.

Reused evidence: [DUX-04 acceptance](dux-04-acceptance.md), final Android receipt `run-20261214T033322Z`, its two delay layout cases/three native journeys, eight enabled control samples and verified cleanup. No new phone session is needed for a documentation handoff. The original 12 proof host tests, isolated TypeScript and other prior native receipts remain qualified by their recorded source hashes and scope.

## Decision and remaining gates

DUX-05 is complete for the bounded presentation/interaction handoff and executable first UI slice. Existing design approval is not reopened. All implementation rows in the checklist remain pending. The first actual UI change belongs to explicitly assigned B5.1 after accepted B2/B3/B4; it is not part of Gemini's server batch.

DUX04-06, original failed/inconclusive pilot outcomes, missing fresh duration-comprehension result and no independent owner retest of final delay labels remain explicit. Full integrated TalkBack/keyboard/IME, Android release checks, first-time participants, platform deferrals and held native-dark/asset/later-release capabilities retain their own gates. No production Design-ready claim is made for HELD rows or the full 78-renderer inventory.
