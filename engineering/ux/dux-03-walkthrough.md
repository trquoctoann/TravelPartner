# DUX-03 — Walkthrough and Exit Checklist

2026-12-14. The external Walkthrough picker loads independent synthetic cases. Review condition changes connectivity/session state without pretending to contact a server. **Design package complete and ready for owner walkthrough; no owner task result or production acceptance has been inferred.**

## Complete representative tasks

| Case | Forward path to exercise | Required result / return |
| --- | --- | --- |
| Trips & overview | Trips → New trip → essentials → ideas → compare → Use this route → inline confirm → Plan | No duplicate shortcuts; useful Overview facts; new trip has no fabricated arrangements; choosing creates only relative structure |
| Compare & edit ideas | Compare any pair among four; replace a slot; open idea → Edit this idea → preview/apply; known route or ordinary confirmation | Candidate assumptions remain explicit; browsing/editing does not change chosen plan; original budget never silently overwritten |
| Save & schedule places | Places → place → Must-go/Backup; Plan → Add → Place → saved/discover → real place → day/time → preview → apply | Saved ≠ scheduled; actual place/visit IDs retained; return to the selected day; repeated visit and day-trip identity are explicit |
| Dates & protected records | Dates → ordinary date preview; inspect separate gap/fold examples; decide every affected booking → apply | No silent DST choice; fixed details/instants retained; Apply blocked until all required choices; Back keeps draft |
| Today & delay | Activity → Shift from here → +60 → shorten the conflicted walk to 60 min → Update decisions → Apply | Walk moves to 12:30 for 60 min; fixed 13:30 museum stays unchanged; Red decision belongs to the affected item |
| Disruption | Today → flexible activity → report closed/weather/delay → preview → skip/defer/Backup → apply; deferred day → Choose a time → preview/apply | Delay is actually included; closure cannot be solved by shorten; no fake Backup feasibility; deferred item remains findable and schedulable |
| Travel & booking impact | Taxi→Bus golden case → inspect both cost comparisons and buffer → timing acknowledgment → apply; separately replace booked service → detach decision → apply | Old booking retains original details; ground access and service replacement are distinct; no external cancellation claim |
| Bookings & accommodation | Add dated/overnight booking → preview → save; add a dated stay segment → preview → stay list → details | Explicit end/check-out date and unknown cost; separate arrangement record; no implied purchase; original details reviewable |
| Checklist & trip settings | Add/edit task; choose status/note/due date; edit warning thresholds/toggles; back/reopen | Unchecked values and typed draft survive; task update independent of schedule conflict; Red cannot be disabled |
| Offline & recovery | Begin a change; set Trip changed elsewhere, then Offline; open conflict; save unrelated task; reconnect → latest preview → reconsider/apply or discard identified draft | Offline does not clear conflict; no blind apply; draft kept; one operation discarded at most; no fabricated acknowledgment |
| Complete & archive | Complete Active trip → confirm; inspect retained tasks/bookings → Archive → confirm → Restore | Open tasks not completed automatically; Active cannot archive; restore returns Completed exactly, not Active |
| Account & devices | Preferences/entry profile; other device removal; temporary lock; unlock; sign-out or received revocation | Temporary lock preserves state; revocation/sign-out removes scoped model before gate; unsent work warning; no personal credentials/files |
| Money & documents · R1.3 | Record linked/unplanned spending → preview → save; document metadata vs downloaded file → open/remove; invalid file; task-linked reminder → task done | Exact amount/FX and no double-counting; per-file offline state; unscanned label; permission/request ≠ delivery; terminal/task events stop requests |

## Architect package checks

- [x] Frozen DUX-01 assets/layout and DUX-02 direction retained; no rejected alternative or radius/color controls.
- [x] Trips → route comparison → confirmation → saved places → actual day assignment is connected.
- [x] Every registered renderer has a family and required content/transition contract in the machine matrix.
- [x] Preview/apply, busy repeat guard, stale basis and per-record/per-item decisions are represented.
- [x] Deferred work has a visible destination and a complete rescheduling path.
- [x] Offline, temporary lock, revocation, lifecycle and release gates have distinct semantics.
- [x] Exact illustrative expense conversion, file rejection and reminder-stop branches checked.
- [x] Remaining R1 field/provider/native cases have screen/action/exception specifications; R2/R3 concepts stay separate.
- [x] Evidence limits, production dependencies and unchanged engineering acceptance decisions are recorded.

## Required later decisions

- [ ] Owner walks the new detailed execution/recovery cases and records acceptance or specific corrections. Earlier DUX-01 flow approval is retained, not reused as approval of these new screens.
- [ ] DUX-04 checks representative first-time users, comprehension, success/backtracking/errors and native screen-reader/keyboard/text-scale/reflow/appearance behavior on actual full screens.
- [ ] DUX-05 settles each chosen slice's live contracts, dependencies (including the global collection gap), component mapping and bounded acceptance tests before assigning application UI implementation.
- [ ] B1's three P2 findings are fixed and independently accepted in its own engineering review; no acceptance is implied by this package.

No performance, usability, screenshot/native-security, provider-feasibility or real sync outcome is inferred from synthetic clicks. Full-screen pixels have not been inspected in this task. DUX-02's separate component Android proof remains valid only for its documented component scope.
