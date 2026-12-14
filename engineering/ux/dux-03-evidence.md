# DUX-03 — Evidence and Disposition

2026-12-14, Asia/Bangkok. Prepared from the 2026-12-11 accepted design baseline. Git remains at `f52627706f54406208e786af8f55a4895694c87e`; the separate B1 code endpoint is `f0f1bd4`. No newer commits were present at final verification.

**Decision: detailed design package complete and ready for owner walkthrough.** The Architect accepts artifact completeness and the checked synthetic interaction contracts. Owner acceptance and full-screen usability/native accessibility are pending; this is not Design-ready or acceptance of application implementation/B1.

## Artifacts

- [Detailed screen/action specifications](dux-03-screen-specs.md): 14 families, forward/back/preview/apply and protected-record rules.
- [Remaining states, R1 screens and R2/R3 concepts](dux-03-state-and-release-matrix.md): explicit C/S depth, exceptions, release and dependency boundaries.
- [Machine screen matrix](dux-03-screen-matrix.json): every registered renderer mapped to a family, flow, content, states and evidence limit.
- [Walkthrough and exit checklist](dux-03-walkthrough.md): complete representative tasks, architect checks and later owner/DUX-04/05 gates.
- [Canonical detailed sample](prototypes/dux-03-review.fragment.html), composed from the frozen visual base plus isolated DUX-03 sources. It is review material, never imported by the application.

## Reproduce

Run from the repository root using the existing environment/dependencies:

```powershell
backend/.venv/Scripts/python.exe engineering/ux/prototypes/build-dux03.py
node engineering/ux/prototypes/verify-dux03.cjs
node engineering/ux/prototypes/verify-review.cjs
node engineering/ux/prototypes/verify-dux02.cjs
```

`build-dux03.py --review-output <absolute-path>` can mirror the exact fragment for the current review conversation. It does not rebuild or rewrite DUX-01. No dependency installation is needed. The checker uses the existing mobile JSDOM dependency with no resource loading; the host supplies Lucide in the conversation.

## Fresh checks

| Check | Result and practical meaning |
| --- | --- |
| DUX-03 source/JSDOM | **1,188 assertions passed**, 12 case selectors, 77 registered renderers, zero script/runtime errors |
| Actual DOM event journeys | Creation → comparison → choose → real place → day; per-booking structural decisions; busy repeat guard; supplied gap/fold choice; ripple and per-item conflict resolution; actual disruption delay; deferred item → destination day → reschedule; transport/old-booking separation; stale/offline → independent task → fresh preview; lifecycle/archive/restore; drafts; exact expenses; file states; reminder stop; account gates |
| High-risk counterexamples | Cross-day shift blocks without 23:59 clipping; one Red acknowledgment cannot cover another; same-day/same-leg/wrong-DayTrip rejected; old busy callback cannot mutate a newly loaded case; fixed/pinned/unrelated records unchanged |
| Inventory/action audit | Machine inventory exactly equals registered renderer IDs; navigation targets and dispatch branches exist; meaningful parent/fallback content; no nested button/input/select actions |
| DUX-01 regression | **143 state/content assertions**, 38 original renderers; accepted hashes match |
| DUX-02 regression | Frozen hashes, 12 contrast pairs × 2 appearances, seven state modes/transitions, four layout settings, draft/repeat/snapshot behavior pass |
| Fragment boundary | Approximately 322 KB, below 1 MiB; literal fragment, embedded accepted photo/logo; no remote font, API/network/storage execution or visual-variant controls |
| Scope | No application/native/backend/dependency/API/database edits, commits, pushes, service operations or device actions; user `.vscode/` preserved; local Vietnamese documents remain ignored/unpublished |

Final fragment: **322,317 bytes**, SHA-256 `9ac4d7c2ea66a13d1b1341ccaf961470aab9ef9f948d62a919aa03404b13a34e`. The conversation review mirror is byte-identical. Six JavaScript/checker files pass syntax checks; 14 package files pass whitespace/conflict/JSON checks and all 21 local documentation links resolve.

The assertion count includes repeated per-renderer navigation/content checks. It is not a task-success percentage or 77 independently validated native screens. Some registered renderers are aliases, compatibility sketches or conditional fallbacks; their exact family/depth is recorded in the matrix. The sample is an explicit synthetic walkthrough, not a second implementation of opening-hours, timezone, routing, money, security or sync engines.

## Findings closed while developing this package

| Design defect found | Final correction |
| --- | --- |
| New trip could inherit sample booking/task/file records | Seed only selected walkthrough fixtures; normal creation starts with empty arrangements |
| A generic resolution could acknowledge several Red items | Separate decisions per activity, recompute conflicts, require every remaining acknowledgment |
| A disruption report could show delay without applying it | Proposed and applied remaining flexible intervals now match; protected records retained |
| Deferred work could disappear from the timeline | Destination-day Time not set section plus complete Choose a time → preview/apply path |
| Going offline could clear an existing conflict | Conflict persists until explicit recovery; unrelated checklist work remains independent |
| A booking review could offer a guessed valid reattachment | Require explicitly supplied validity plus matching actual target/date; conservative sample otherwise keeps Needs review |
| Replacing travel could mark an unrelated booking | Ground access and booked-service replacement are separate; the relevant synthetic transit record retains original details |
| FX conversion omitted a target currency exponent | Exact BigInt conversion includes source and target scale with declared half-up fixture rounding |
| Busy callback could run after changing walkthrough | Bind the callback to its original model and basis; abandoned callback cannot mutate the new case |
| Document Open had no destination | Returnable synthetic saved-file screen; metadata/download/open/remove states remain distinct |
| Terminal actions and source dates could be ambiguous | Exact archive restoration, stale-confirmation guard and explicit overnight end dates; no external cancellation claim |

These are prototype/design corrections only. They neither silently fix nor accept the independently reviewed B1 application code.

## Limits and next gate

No new browser pixel inspection, physical Android run, native screen-reader session, representative-user test, provider request, server acknowledgment, SQLCipher/key purge, file transfer or notification delivery was performed in this task. Source contrast roles and the earlier bounded DUX-02 component Android observations are retained; they do not establish full-screen native accessibility.

The full route editor, source/FX/refund detail, cross-zone/overnight domain evaluation, real provider/duplicate/hours checks, complete affected-entity diff, global Saved read contract, actual queue/410/entitlement recovery, secure file handling and OS reminders remain specified integration cases. Review their C/S depth before choosing a DUX-05 slice. DUX-04 supplies the missing representative-user/full-screen-native evidence.

Next: owner walkthrough of the new detailed cases, targeted correction if needed, then DUX-04. Production UI changes require a separate bounded implementation assignment with accepted dependencies. R1.1/platform deferrals and B0 acceptance stay closed; B1 still requires its own three-P2 fixes and independent review.
