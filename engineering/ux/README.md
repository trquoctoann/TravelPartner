# TravelPartner UX Programme

## Current decision — 2026-12-16

**DUX-01 is ACCEPTED — COMPLETE.** The owner selected **Monochrome Journeys revision 3**, before Warm Journeys and the small-control experiment. The original interface and accepted core flow are frozen. Only the preview's external caption now records acceptance. See the [final acceptance](dux-01-acceptance.md).

| Package / artifact | Current disposition |
| --- | --- |
| [DUX-05 implementation handoff](dux-05-implementation-handoff.md) | Bounded Design-ready handoff complete: actual component/runtime deltas, screen/action mappings, source ownership and explicit held scope |
| [DUX-05 original first-slice template](dux-05-first-ui-slice-prompt.md) | Historical template. The formal `engineering/r1-2-b5-1-implementation-prompt.md` and `engineering/r1-2-b5-1-acceptance-checklist.md` retain B5.1's executed scope. B5.1 is independently ACCEPTED LOCALLY at `12ed703` (production `6a78092`, tests `1261f79`), 22/22 bounded criteria PASS, B51-F1/F2 closed; local final record `engineering/r1-2-b5-1-final-review-2026-12-15.md`. B5.2 accepted locally at `5f69ff7` (source/tests `550f031`), F1/F2/F3 closed, 24/24 bounded rows PASS; B5.3 accepted locally at `7c4686a` (source/tests `05c9f85`), F1/F2 closed, 36/36 bounded criteria PASS; B4 and DUX acceptances retained |
| [B5.3 bounded assignment](../r1-2-b5-3-implementation-prompt.md) | **Accepted locally at `7c4686a`**, source/tests `05c9f85`; [final independent review](../r1-2-b5-3-final-review-2026-12-16.md), F1/F2 closed, [36-row checklist](../r1-2-b5-3-acceptance-checklist.md) 36/36 PASS; next B5.4 assignment preparation, B5.4/B6/device/participant acceptance separate |
| [DUX-05 mapping](dux-05-screen-mapping.json) | Existing paths versus proposed routes, 13 screen families / 19 action contracts; 11 READY core families, 2 HELD families; no native inventory claim |
| [DUX-05 checklist and evidence](dux-05-acceptance-checklist.md) | Handoff accepted within scope; implementation/device/participant gates remain pending. [Source evidence](dux-05-evidence.md) records exact limits |
| [DUX-04 final acceptance](dux-04-acceptance.md) | ACCEPTED — COMPLETE for the bounded design/prototype round, owner pilot and representative Android checks. Final delay regression and cleanup verified |
| [DUX-04 protocol](dux-04-usability-protocol.md) | Round complete within its defined scope. First-time-user, full assistive-technology and product-integration evidence retain explicit gates |
| [DUX-04 findings](dux-04-findings.md) | Reproduced focus, announcement/form-error and Active-place action corrections; original visual concept retained |
| [DUX-04 evidence](dux-04-evidence.md) | Source/host/native/participant evidence separated; no first-time-user or full accessibility result inferred |
| [DUX-04 interaction corrections](dux-04-interaction-refinements.md) | Owner U01–U05 refinements: Current route vs In comparison, distinct save/schedule, direct same-day entry and one ordinary save, one delay workspace, per-change recovery |
| [DUX-04 owner pilot](dux-04-owner-pilot.json) | Five initial tasks, two correction retests and final owner feedback retained. Delay exception closed by Architect after source/host/Android verification, with no invented owner retest |
| [DUX-03 detailed specification](dux-03-screen-specs.md) | Detailed package complete, with later DUX-04 owner-pilot corrections accepted. Original design retained; no production UI integration |
| [DUX-03 review tasks](dux-03-walkthrough.md) | 12 synthetic task cases; bounded owner-pilot results recorded separately in DUX-04. DUX-05 now supplies the bounded implementation handoff |
| [DUX-03 state/release matrix](dux-03-state-and-release-matrix.md) | Remaining R1 screen/input/exception contracts; R2/R3 concepts; clickable vs specified depth explicit |
| [DUX-03 machine screen matrix](dux-03-screen-matrix.json) | Original 77-renderer snapshot plus the DUX-04 per-change detail (78 current renderers); no native-screen count claim |
| [DUX-03 evidence](dux-03-evidence.md) | Original snapshot: 1,188 source/JSDOM assertions, no new pixel/native/participant check at that checkpoint. Later results are in DUX-04 evidence |
| [DUX-03 detailed sample](prototypes/dux-03-review.fragment.html) | Synthetic clickable design, isolated from application sources; current and R1.3 cases separated |
| [DUX-01 final acceptance](dux-01-acceptance.md) | Complete: IA, core flows and representative R1 wireframes; owner-only acceptance |
| [DUX-02 acceptance](dux-02-acceptance.md) | COMPLETE: bounded component foundations, Architect acceptance under the approved design brief |
| [DUX-02 foundations](dux-02-foundations.md) | Contrast, system-font and state contracts; production mapping deltas retained |
| [DUX-02 token dictionary](dux-02-tokens.json) | Original extraction plus resolved roles; main palette retained, no production token/font change |
| [DUX-02 component study](prototypes/dux-02-components.fragment.html) | Seven-state system-font adaptation; frozen DUX-01 preview unchanged |
| [DUX-02 evidence](dux-02-evidence.md) | 12 contrast pairs across two appearances; DOM checks; 18 existing-native-primitive host tests; native mapping deltas |
| [DUX-02 Android validation](dux-02-android-validation.md) | Physical 1/1.45/2 scaling, adaptive bounds, 14 state/scale cases and corrected two-appearance focus/press regression; cleanup verified |
| [Evidence](dux-01-evidence.md) | Final source/state/action audit and explicit evidence limits |
| [Information architecture](dux-01-information-architecture.md) | Accepted flow baseline |
| [Screen/action contracts](dux-01-screen-contracts.md) | Accepted representative families and existing contract mapping |
| [Journey/release coverage](dux-01-journey-coverage.md) | Full-product continuity; later detailed-design obligations remain explicit |
| [Planning flow audit](dux-01-flow-audit.md) | Corrected findings and forward/back/edit/cancel behavior |
| [Task record](dux-01-task-walkthrough.md) | Owner approval recorded separately from unreported per-task metrics |
| [Canonical review fragment](prototypes/dux-01-review.fragment.html) | Frozen selected design; Wireframes default, Concept selectable |
| [Wayfold identity](brand/README.md) | Retained in the selected design; native assets unchanged |
| [Earlier owner flow approval](dux-01-owner-flow-acceptance.md) | Historical approval, now followed by final package acceptance |
| [Restoration history](visual-restoration-2026-12-11.md) | Original visual baseline and provenance |

Build with `backend/.venv/Scripts/python.exe engineering/ux/prototypes/build-review.py`. Run the state/content harness with `node engineering/ux/prototypes/verify-review.cjs`. Templates, script, CSS and embedded assets are maintained together. The fragment uses the conversation visualization runtime; it is not an application entry point or a production architecture.

The accepted CSS, journey script and canonical fragment retain their original bytes through scoped Git attributes. The builder emits CRLF explicitly so the recorded Windows SHA-256 values also reproduce from a checkout with automatic line-ending conversion disabled.

The sample uses synthetic data and simulated normal/offline/conflict/lock states, with no API/storage/security/sync integration. Generated imagery is illustrative. Its 38 renderers represent the core planning slice plus supporting content sketches; they do not constitute every completed R1 native workflow.

**DUX-02 is ACCEPTED — COMPLETE** for contrast roles, system-font direction, component states and bounded source/host/physical Android feasibility. The approved layout and palette remain frozen. **DUX-03 detailed package is complete**, followed by the owner pilot and **DUX-04 bounded round acceptance**. **DUX-05 is complete for its bounded Design-ready handoff**, including a prepared first UI slice. B2/B3/B4 are now accepted (`bbbea016`, `611f251`, `9415688`); the formal B5.1 assignment records shared foundations, Trips/create/Overview and working read-only/navigation continuations. B5.1 is now independently accepted locally at `12ed703` (production `6a78092`, tests `1261f79`): B51-F1/F2 and standalone verification closed, 22/22 bounded criteria PASS, fresh reviewer Jest 27 suites / 230 tests and type/API/config/Hermes/source-matched CI green. The initial report and failed receipts remain history. The approved concept is unchanged; B5.2 is now independently accepted locally at `5f69ff7` (remediation source/tests `550f031`), F1/F2/F3 closed, 24/24 bounded criteria PASS; fresh full Jest 28 suites / 259 tests and the three unchanged independent correctness probes pass. B5.3 is now [independently accepted](../r1-2-b5-3-final-review-2026-12-16.md) at `7c4686a` (remediation source/tests `05c9f85`), F1/F2 closed and [checklist](../r1-2-b5-3-acceptance-checklist.md) 36/36 bounded criteria PASS. Fresh reviewer full Jest passes 29 suites / 320 tests and the unchanged booking correctness probe passes 1/1. The [B5.3 assignment](../r1-2-b5-3-implementation-prompt.md) retains scope; next is B5.4 assignment preparation. The [review register](../review-register.md), [B5.2 final review](../r1-2-b5-2-final-review-2026-12-16.md) and [B5.2 checklist](../r1-2-b5-2-acceptance-checklist.md) preserve the earlier decision. Later slices retain separate gates. Unobserved first-time-user, full assistive-technology and product-native validation retain their own gates.

Build the separate detailed sample with `backend/.venv/Scripts/python.exe engineering/ux/prototypes/build-dux03.py`; check it with `node engineering/ux/prototypes/verify-dux03.cjs`. Its default is the selected concept with system-font/component adaptations, not a new visual variant. See the evidence file for reproducible checks and the exact C/S boundary. B1 fixes and acceptance are recorded in the independent engineering review; this design work does not change that batch.

Owner-requested cleanup removes the rejected Warm/small-control specifications, experimental styles/checker, superseded TP logo and generated logo exploration. The accepted design sources, canonical Wayfold assets, restoration provenance and reproducible DUX-02 proofs remain. Only final review mirrors and the two original restoration snapshots are retained in the conversation's visualization directory.

R1.1 remains accepted with documented platform deferrals. B0 and B1 acceptance are recorded in their independent engineering reviews. The earlier 2026-12-14 source audit described B2 work in progress; the current B2–B4 acceptance and B5.1 acceptance status above supersede that historical state. Native/offline/security/domain and release boundaries remain fixed. DUX-03 was committed as `44d743c`, completed B1/B2 planning as `d47dc65` and DUX-04 as `5244034`, at the owner's request. DUX-02 and final DUX-04 proof cleanup are verified, including original display values and removal of the separate proof package. Ignored Vietnamese working documents remain local/unpublished, and `.vscode/` is preserved.
