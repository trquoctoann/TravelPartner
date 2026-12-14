# DUX-05 — Handoff and Implementation Acceptance Checklist

2026-12-14. **ACCEPTED — COMPLETE for the bounded Design-ready handoff**, by Architect decision under the owner's existing visual/flow approval. The acceptance applies to the presentation/interaction contracts and first-slice assignment, not implementation or all-release native coverage. [Handoff](dux-05-implementation-handoff.md), [mapping](dux-05-screen-mapping.json), [evidence](dux-05-evidence.md).

## Handoff checks

| ID | Criterion / actual disposition | Result |
| --- | --- | --- |
| D05-H01 | Accepted DUX-01/02/04 authority and precedence retained; no new visual variant, font, main color or layout | PASS |
| D05-H02 | Actual accepted source baseline and completed commits recorded; B2 concurrent draft explicitly unreviewed | PASS |
| D05-H03 | Existing files versus proposed routes/components distinguished; every mapped existing path resolves | PASS |
| D05-H04 | Runtime local reads/queue, domain previews and future B4 adapter gaps have explicit owners; no new data/clock/queue authority | PASS |
| D05-H05 | Production blue/grey theme versus accepted token deltas, shared consumers and light/dark boundaries recorded | PASS |
| D05-H06 | Font, 48dp targets, opaque busy/pressed/focus, form identity/error association and large-font navigation reflow specified | PASS |
| D05-H07 | Overview facts, any-pair comparison, chosen/current identity and ordinary one-save/day-context flows mapped | PASS |
| D05-H08 | Delay Undo/Reset/Cancel/Back/Save, previous pending retention and exact SKIP_TO_BACKUP bridge settled | PASS |
| D05-H09 | Booking cancellation scope, checklist NOT_STARTED label bridge, money/time and lifecycle protection retained | PASS |
| D05-H10 | Per-change dependencies and 409/410/426/lock/revocation recovery mapped to accepted storage/coordinator seams | PASS |
| D05-H11 | Existing R1.1 advanced functionality/deep links retained; smaller proof cannot replace complete native editors | PASS |
| D05-H12 | Global collection, S-only details, future releases, native dark/icons and provider/map gaps explicitly HELD | PASS |
| D05-H13 | English copy/assets/synthetic-content policy and first UI slice with prerequisites, scope, checks and stopping point supplied | PASS |
| D05-H14 | Source/mirror invariance, JSON identities/references, local links, hygiene and diff checks recorded without new device/participant claims | PASS |

## Future implementation checks — not executed by DUX-05

All rows below are **PENDING / GATED**. They do not prevent a design-handoff decision; they prevent claiming the native UI or R1.2 is delivered. The assigned implementer supplies exact receipts, and the independent reviewer decides acceptance.

| ID | Acceptance scenario | Owner / gate |
| --- | --- | --- |
| D05-I01 | B2/B3/B4 accepted commits and generated contracts recorded; actual typed local reads, previews, queue and clock mapped before UI activation | B5 entry |
| D05-I02 | Single token/theme migration covers auth/lock/legacy consumers without visual/semantic regressions; no new font/SDK/dependency | B5.1 source + host |
| D05-I03 | Every action has ready/pressed/focus/busy/unavailable/error/offline behavior; busy stays opaque and repeated presses create one write | B5.1–4 RNTL |
| D05-I04 | Trips/create/Overview metadata, selected route, unset/relative dates, travelers/currency, budget/review facts and navigation return remain correct | B5.1 RNTL |
| D05-I05 | All visible trip/global navigation destinations work or explain actual unavailability; preserved deep links/auth recovery/account devices; no duplicate body Saved/Profile | B5.1 router + host |
| D05-I06 | N>2 ideas compare by explicit pair/slot replacement; no browsing writes; exact duration/headcount/cost completeness, standard/shortcut and same-plan behavior retained | B5.2 interaction + domain |
| D05-I07 | Plan retains exact day/visit/transfer/DayTrip through picker/time/save/cancel; category plus Must-go; save-only never creates schedule; scheduled visits remain accurate | B5.2 RNTL + B4 |
| D05-I08 | Ordinary add validates/applies once; invalid/unknown/closed/DST/changed-impact handling preserves input and uses actual domain rules | B5.2 integration |
| D05-I09 | Today UTC/zone/midnight/leg context and effective state use accepted clock; unanchored cached view remains safe; opening creates no lifecycle write | B5.3 + B6 |
| D05-I10 | Delay has reversible per-item choices; Reset/Cancel/Back zero writes; Save one write; stale async previews ignored; busy and local transaction failure safe | B5.3 interaction + fault |
| D05-I11 | Earlier saved/pending work survives Reset/Cancel; Skip marks actual SKIPPED/UNSCHEDULED and valid Backup effect only after Save; skipped history remains reachable | B5.3 + B4 integration |
| D05-I12 | Fixed/pinned/DONE/unrelated items protected, multiple Red impacts explicit, lawful KEEP_NEEDS_REVIEW remains Red, no forced old preview | B5.3 canonical + integration |
| D05-I13 | Disruption/defer/swap/transport use real scope/anchor/sources, distinguish plan/quote costs and booking detach, one atomic command | B5.3 integration |
| D05-I14 | Booking/lodging/review exact times/targets, explicit local cancellation, retained history and forecast replacement; no external cancellation/refund claim | B5.3 integration |
| D05-I15 | Checklist independent lifecycle and DATE_ONLY semantics; no DONE-to-booking promotion or OS notification claim; lifecycle/terminal/restore guards preserved | B5.3 integration |
| D05-I16 | Queue supports arbitrary actual change list, head/dependent/independent scopes, 409/410/426/backoff, ACK truth and identified discard without unrelated loss | B5.3–4 fault + B4 |
| D05-I17 | Lock-before-render, revocation/purge/account transition, unsent-change warning, sensitive-route/log redaction and protected storage hold | Existing security suite + B6 |
| D05-I18 | Forms retain identity, drafts, caret/day/scroll through errors, live font/width changes and background return; IME and rapid human input tested separately | B5 host + B6 human device |
| D05-I19 | Actual controls >=48dp and readable 1/1.45/2 text at 360/407dp, navigation reflow, safe area/keyboard, contrast/focus/pressed states | B5 host + B6 physical |
| D05-I20 | TalkBack speech/order/error announcements and full hardware-keyboard traversal measured on actual integrated screens; iOS/dark retain their applicable gates | B6 / platform follow-up |
| D05-I21 | Representative first-time-user comparison/save-only/day-entry/delay/multi-change tasks recorded honestly, with assistance and failed/inconclusive attempts retained | Participant follow-up; DUX04-06 |
| D05-I22 | Full mobile/type/Hermes/generated-contract/regression/hygiene checks, current source and real Android build/offline/security/clock receipts; T1 retained until actually resolved | B5/B6 independent review |

No user attempt, native integration result or first-time comprehension rate is supplied by this checklist. The latest DUX-04 delay labels were device-automated, not independently owner-retested. Those limits remain unchanged.
