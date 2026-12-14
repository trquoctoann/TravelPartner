# TravelPartner UX Programme

## Current decision — 2026-12-14

**DUX-01 is ACCEPTED — COMPLETE.** The owner selected **Monochrome Journeys revision 3**, before Warm Journeys and the small-control experiment. The original interface and accepted core flow are frozen. Only the preview's external caption now records acceptance. See the [final acceptance](dux-01-acceptance.md).

| Package / artifact | Current disposition |
| --- | --- |
| [DUX-03 detailed specification](dux-03-screen-specs.md) | Detailed package complete; ready for owner walkthrough. Original design retained; no production UI integration |
| [DUX-03 review tasks](dux-03-walkthrough.md) | 12 synthetic task cases; new owner walkthrough and DUX-04/05 gates pending |
| [DUX-03 state/release matrix](dux-03-state-and-release-matrix.md) | Remaining R1 screen/input/exception contracts; R2/R3 concepts; clickable vs specified depth explicit |
| [DUX-03 machine screen matrix](dux-03-screen-matrix.json) | All 77 registered renderers mapped; no claim of 77 validated native screens |
| [DUX-03 evidence](dux-03-evidence.md) | 1,188 source/JSDOM assertions; original DUX-01/02 checks pass; pixels/native/users not newly checked |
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

**DUX-02 is ACCEPTED — COMPLETE** for contrast roles, system-font direction, component states and bounded source/host/physical Android feasibility. The approved layout and palette remain frozen. **DUX-03 detailed package is complete and ready for owner walkthrough**, with its synthetic evidence limits explicit. DUX-04 representative usability/full native accessibility and DUX-05 bounded implementation handoff retain their own gates. No Design-ready or application implementation is claimed.

Build the separate detailed sample with `backend/.venv/Scripts/python.exe engineering/ux/prototypes/build-dux03.py`; check it with `node engineering/ux/prototypes/verify-dux03.cjs`. Its default is the selected concept with system-font/component adaptations, not a new visual variant. See the evidence file for reproducible checks and the exact C/S boundary. The independent B1 review requested three P2 fixes; this design work does not accept or fix that batch.

Owner-requested cleanup removes the rejected Warm/small-control specifications, experimental styles/checker, superseded TP logo and generated logo exploration. The accepted design sources, canonical Wayfold assets, restoration provenance and reproducible DUX-02 proofs remain. Only final review mirrors and the two original restoration snapshots are retained in the conversation's visualization directory.

R1.1 remains accepted with documented platform deferrals; B0 is accepted locally at `05c6435` after independent review. Gemini's execution-domain work is separate and is not reviewed by this decision. Native/offline/security/domain and release boundaries remain fixed. The cleaned English engineering/UX package is committed at the owner's request; it includes no production application/DB/native/service changes. The separate synthetic Android proof was removed after testing. Ignored Vietnamese working documents remain local/unpublished; `.vscode/` is preserved.
