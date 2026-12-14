# DUX-04 — Usability and Accessibility Round 1

2026-12-14, Asia/Bangkok. The owner authorized this round after local commit `44d743cc82f2492a5a93ba46d2348b86d10ce70e` captured DUX-03. No push was requested. Keep Monochrome Journeys revision 3 and the accepted DUX-02 palette, layout and system-font direction.

## Participants and evidence types

The owner volunteered for a 10–15 minute pilot. Record this as **owner pilot**, not a representative first-time participant. Do not infer task success from agreement with a design or from scripted automation. A task observation must distinguish the participant's report, actual device endpoint state and assistance provided. Do not store a participant name, device endpoint, pairing code or personal travel information in published engineering records.

This round separates:

1. Architect heuristic/cognitive walkthrough of the full synthetic prototype, with reproducible source/DOM findings.
2. Actual native bounds, text and action observations on a separate representative-screen proof built from accepted native source, using synthetic data.
3. Owner pilot task outcomes and comprehension, reported without leading instructions.
4. Remaining first-time-user and complete native assistive-technology/product integration evidence.

The HTML and native proof are design evaluation tools. The native proof covers a bounded subset of screen content and scenarios, not all 77 DUX-03 renderers, complete R1 implementation or provider/domain/sync/security functionality. Existing B1 work remains independently reviewed; no changes to Gemini-owned application/domain files belong to this task.

## Moderation

Give the goal, not the button sequence. Let the participant try unaided. If they stop, ask what they expected and offer one neutral prompt before describing a specific control. Record all assistance. Do not change or automate the phone while the participant is attempting a task. Resume diagnostics only after they report finishing or explicitly return control. Timing is unmeasured unless actually captured; never derive it from chat delays. Before resetting a case, record its result.

Use ordinary travel goals with synthetic information. Do not ask for passwords, real bookings, passport files, bank details or personal location. English is the product language; record whether comprehension was affected by language familiarity separately from navigation.

## Pilot tasks

| ID | Unprompted scenario | Observable outcome | Comprehension question |
| --- | --- | --- | --- |
| U01 | You already have a Japan trip. Inspect two route ideas to understand which is shorter, without replacing your current plan. | Find comparison; identify duration/headcount; return without a plan write | Did viewing/comparing change the chosen route? |
| U02 | Keep Sensō-ji as a place you want to visit, but do not put it into any day yet. | Must-go saved; no scheduled item | Is it already in the itinerary? What would make it appear there? |
| U03 | From the Plan for Day 2, put Sensō-ji at 10:00 for 90 minutes, checking the proposal before saving. | Plan retains Day 2 automatically when selecting a place; no repeated day choice; exactly one apply; return to Day 2 | Is it saved only on this phone, or confirmed by the server? |
| U04 | In the supplied active-day example, you are one hour late. Keep the museum's 13:30 booking and adjust the flexible walk so it still ends before that booking. | Inspect conflict, shorten walk, preview/apply; museum unchanged | Which time changed, which did not, and why? |
| U05 | A trip change could not be accepted because the plan changed elsewhere. Keep your draft and return to the plan without claiming it has synced. | Kept draft/conflict persists; no forced stale apply | What is saved locally, and what must happen before this change can sync? |

The native proof uses supplied route pairs, one place, two selectable days and one specific delay-resolution case. An action outside that bounded scenario is marked/explained as unavailable; use the full DUX-03 specification for omitted fields and release families. This limitation cannot be scored as demonstrated complete product support.

## Outcome recording

For each attempt record `UNAIDED_SUCCESS`, `ASSISTED_SUCCESS`, `NOT_COMPLETED`, `NOT_ATTEMPTED` or `INCONCLUSIVE`; comprehension `CORRECT`, `INCORRECT` or `NOT_OBSERVED`; assistance; reported confusion; actual state if captured after return of control. No success percentage is useful for a single owner pilot. A scripted device journey is an automation receipt, never a participant outcome.

## Native test matrix

Use the owner's current explicitly supplied paired endpoint, existing install/input/font authorizations and a new synthetic package `com.travelpartner.dux04proof`. Do not overwrite a pre-existing proof or production package. Measure the actual reported font scale/frame width, control bounds and text line boxes; capture only while the proof owns the focused window. Images can contain phone overlays, so raw captures remain ignored.

Normal light samples: Overview, comparison, scheduling, Today, delay workspace and conflict. Add selected 360dp/font-2 samples; scheduling at 1.45; selected dark samples; offline recovery/conflict and lock. The multi-change extension adds recovery at normal/large font and dependent-change detail. These are constrained frames on one phone, not several physical devices. Exercise real taps through save-place versus scheduling, one validated ordinary save, delay resolution and keep-draft. Initial U03/U04 were presented with the earlier preview steps; retain those observations. Their owner-directed refinements use inline review/one save and one delay workspace, as defined in the correction document. Assess keyboard/error/focus and TalkBack separately; XML accessible labels or an announcement API call alone do not prove spoken behavior.

Restore the original font/size/density. The automated runner uninstalls in `finally` unless explicitly leaving a passed proof for the agreed pilot; such a run records **cleanup pending** until the pilot ends and removal is verified. No global security/privacy or notification settings are changed by this proof. Native diagnostics write only synthetic layout/state into the proof's own private sandbox for ADB inspection.

## Severity and decision

P1: loss/exposure/destructive misunderstanding, or no safe completion of a critical task. P2: recurring task failure, incorrect confidence about schedule/booking/sync, lost input/focus, or unreadable/unreachable essential control. P3: recoverable friction/copy clarity with a safe complete path.

Fix task-blocking design/presentation findings within the accepted concept and log before/after evidence. Do not silently fix production code. Close a bounded round only when no known critical misunderstanding remains in its actually observed tasks and its evidence limits are named. Unobserved first-time-user, full-screen TalkBack/iOS and production integration cases stay open to their own gates. DUX-05 Design-ready is a later explicit slice decision, not an automatic consequence of this round.

The bounded round was closed on 2026-12-14 in the [final acceptance](dux-04-acceptance.md), following broader owner approval, corrected-delay native verification and verified cleanup. Original task failures and unobserved comprehension remain in the pilot record; acceptance does not convert them into participant passes. DUX-05 remains the next separate stage.
