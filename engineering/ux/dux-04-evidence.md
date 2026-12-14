# DUX-04 — Round 1 Evidence

2026-12-14, Asia/Bangkok. **ACCEPTED — COMPLETE for the bounded design/prototype round**, following broader owner approval and the final corrected-delay Android receipt. See the [final acceptance](dux-04-acceptance.md) for the Architect's decision and retained evidence limits. DUX-03 was committed locally as `44d743cc82f2492a5a93ba46d2348b86d10ce70e` before this round. No push was requested or performed. Gemini independently added `0f97028`, `4a7d47a` and `bf20008` during this work. Their separate independent review initially requested further B1 changes; the subsequent B1 acceptance is recorded in [its engineering review](../r1-2-b1-review-2026-12-14.md). This UX round grants no engineering acceptance to B1 or B2 work.

The [protocol](dux-04-usability-protocol.md), [finding log](dux-04-findings.md) and [owner-pilot record](dux-04-owner-pilot.json) separate source/automation, actual Android and participant evidence. Keep the approved concept, main colors and layout.

## Source and host receipts

| Receipt | Result | Evidence limit |
| --- | --- | --- |
| `node engineering/ux/prototypes/verify-dux04.cjs` | 968 assertions pass after the final delay correction | Real JSDOM focus/DOM events, accessible names, form error association, Active-place save, one navigation, retained input and reversible delay/cancel semantics |
| `verify-dux03.cjs` | 1,220 assertions pass after the final delay correction | Existing synthetic journeys plus reset/cancel retention of earlier saved work and one explicit skip save |
| `verify-review.cjs` | 143 assertions / 38 original renderers pass | Original frozen DUX-01 still intact |
| Isolated proof host suite | 12 tests pass after the final delay correction | Component identity survives typing, one save, protected fixed time, kept conflict, invalid value retention, reversible choices and cancellation. Host rendering cannot measure Android glyph layout |
| Isolated proof TypeScript | Pass | Dedicated temporary config checks only the proof and shared primitives; no production typecheck/review of Gemini changes implied |

The first targeted DOM focus assertion failed before correction, then passed after the prototype refinement. No new main color, layout variant or font is introduced. The existing DUX-03 fragment has DUX-04 semantic/action refinements; the raw fragment hash in the earlier DUX-03 evidence identifies the pre-refinement commit snapshot, not the current file.

## Android provenance and interrupted receipts

Separate package `com.travelpartner.dux04proof`, built from accepted native source `05c6435ae074e9264faecb04546e5e4ea59f5b19` plus isolated proof sources and accepted design tokens. No production registration, app prebuild, dependency update, account/provider/sync access or security-plugin change. Synthetic runtime/layout diagnostics are written only in this proof's private sandbox. Raw captures/reports/APKs remain ignored under `.local/dux04-android/`; do not publish connection endpoints or phone overlays.

The same physical Redmi handset is used. Reported system values, actual scales and measured frames belong to each receipt; a 360dp frame is not another device. The test matrix and `--leave-for-pilot` cleanup rule are defined in the protocol.

| Receipt | Disposition |
| --- | --- |
| `run-20261214T013406Z` | Install rejected before any case. Original font 1.0, size/density and production package preserved; proof absent, no cleanup errors. Owner then confirmed readiness |
| `run-20261214T013645Z` | OEM foreground fields required the previously proven fallback to the resumed proof activity when the focus field is absent. Capture refused; not a screen pass/failure. Cleanup complete |
| `run-20261214T013726Z` | Seven cases completed before a measured line-width assertion interrupted the 200% comparison case. Original font restored and proof removed. The extent included trailing whitespace; actual comparison capture was inspected and visible words fit. Do not describe this interrupted attempt as an 18-case pass |
| `run-20261214T014039Z` | Ten cases completed from case 7 before the sparse-lock checker interrupted. Cleanup complete; only those ten entries count as new passes |
| `run-20261214T014328Z` | Sparse lock case and four native journeys completed; original font 1.0 restored. Proof deliberately remained for the owner pilot; subsequent `pilot-cleanup.json` verifies removal, original display values and unchanged production package |

Baseline coverage across the three case receipts is **18 distinct cases / 221 measured element records**, not one uninterrupted run. The second receipt completed ten cases before the sparse-lock checker expected too many elements; its cleanup passed and the final receipt checked the two actual locked-screen elements separately. The baseline automated journeys covered save versus schedule/one apply, delay shortening with protected museum time, keep-draft preserving pending conflict, and actual native typing/error retention. These are not participant results.

Enabled opaque flat-pair inspection of the completed case entries sampled **18 controls**; minimum measured contrast **12.607:1**. Antialiased edges, photos, disabled controls and full-screen accessibility are excluded. Android-reported trailing-space advances were recorded for two comparison lines and one draft line at 200%; their captures were inspected with no visible word clipping. That review independently found the navigation word-breaking problem, logged as DUX04-07 rather than hidden by a passing bounds check.

The revised proof adds large-font navigation reflow, consistent direct-conflict state, hardware focus on generic targets and the owner-reported chosen-route identity correction. Its separate regression must be recorded against its own APK hash. The owner pilot began on the baseline APK at normal scale; never relabel those attempts as testing the later revision.

APK under these checks: SHA-256 `31271d25e327eb7ab1e6ef3d8854ea620f56ca2399b866af8a3681d15c220f5e`; proof source SHA-256 `36e585d2bbb384fcf242883c60dad0b328dccba476de2782b4f033dc4dfc8b13`. The earlier built APK is not the checked layout/diagnostic artifact. Current builder rejects source changes during a rebuild and verifies its workspace path.

The checker records, rather than silently waiving, Android-reported line advances that exceed a box only when the line ends in whitespace. Each such case requires image review. Non-whitespace overflow and insufficient measured control bounds still fail. A declared label/announcement or accessible XML node alone is not TalkBack/keyboard-focus acceptance.

## Owner pilot and retained gates

The owner volunteered; all five tasks and two correction retests are recorded in the pilot JSON. Initial U01 duration comprehension was incorrect and U02 scheduled a place despite the save-only goal. Those outcomes remain unsuccessful. U02-R1 separates saving from scheduling successfully. U03 and U04 completed their targets with correct local-save/protected-booking comprehension, while exposing unnecessary steps. U05 correctly identified retained/unsynced intent, but its final Conflict screen does not establish return-to-plan completion. The owner also exposed an internal fixture loader in the product UI and requested several-change support. U01-R1 confirms clearer current-route identity, while comparison wording still needed correction; no duration numbers were supplied in that retest.

Device end state is separate corroboration and is read only after control is returned. The owner is already familiar with this project; do not report first-time-user success rates. Timing is unmeasured. The [interaction corrections](dux-04-interaction-refinements.md) preserve the initial failures and define the refined candidate for a final owner review, rather than claiming that five tasks automatically passed.

## Refined native artifacts

| Receipt / artifact | Actual result |
| --- | --- |
| `dac8efe9ebf04c4584b8dddf32839dbbd7281b0ba504d6b11c642a8ef9ccbc9b` / `run-20261214T020008Z` | Seven selected cases and six scripted journeys passed. Eight sampled enabled flat controls, minimum 12.607:1. Actual Back focus added 4,384 ink pixels; Enter opened Trips. Owner correction retests and U03–U05 used this artifact. It still had the older preview/delay sequence. The later `pilot-cleanup.json` verifies removal and restoration |
| `2fc978534aea2c1b34fa66f201a98f9c7b638526699699c6aef5461b7f99fd66` / `run-20261214T022917Z` | Two completed cases (Overview normal, comparison at font 2/360dp), then ADB daemon interruption. Cleanup complete. The comparison bottom image confirms actual two-column navigation with unbroken labels |
| Same `2fc978…` / `run-20261214T023138Z` | Nine completed cases (8, 9, 10, 11, 14, 16, 18, 19, 20), then native input assertion failed. Four earlier scripted journeys completed: direct ordinary save, retained Plan Day 2, unified delay, kept conflict. Seven sampled flat controls, minimum 12.607:1. Not a full-run pass. Cleanup complete |
| Same `2fc978…` / `run-20261214T023734Z` | Diagnostic journey-only repeat showed rapid ADB text injection produced **5:00**, not the intended **25:00**, before submitting. Retain this failed attempt; it does not demonstrate acceptance of 25:00 by validation. Capture confirms the displayed value. Cleanup complete |
| `49e78f0cc0249749459e85d212fcd7bb7b9ee747e5cf3ac796bae9fea799295c` / `run-20261214T024129Z` | **PASS**, seven selected cases (0, 1, 5, 10, 14, 16, 20) and six native journeys. Paced native input is exactly 25:00 before submit; afterward it remains 25:00 with correction error, same form and zero writes. Nine sampled opaque flat controls, minimum 12.607:1. Back focus again adds 4,384 ink pixels and Enter opens Trips. Original font 1.0 and original size/density restored; production package unchanged. Proof was intentionally left installed for the final owner review; subsequent `pilot-cleanup.json` verifies removal |

The current candidate distinguishes Current route from In comparison, saves ordinary valid visits once, consolidates delay input/impact/decisions, and shows needs-review/dependent/independent pending changes. The queue and large delay captures in `023138Z` were visually reviewed; no visible text clipping was found in these captured portions. This is not a complete full-screen/TalkBack certification.

The source SHA-256 for that pre-delay-correction artifact is `eeb890f9b9cc9f8aacdad5b58a1234e58f0ec2a8679a9988b47891929b63bca7`. The proof's diagnostic effect was missing several input dependencies; those were added so diagnostics do not depend on incidental layout changes. The runner now records the intended input before submission, paces native character injection, and refuses to count a different value as the invalid-time test. The rapid-injection failure is not erased by the paced pass. Human typing/IME reliability and complete product-native integration remain explicit follow-up observations; this isolated harness does not establish a production typing defect or its absence. The actual final error capture was reviewed. A notification obscures the upper header of the final normal comparison capture; that obscured region is excluded, raw images remain ignored, and no notification content is transcribed or published.

Final owner review was requested against `49e78…`, starting at the externally initialized multi-change list and then checking Current route / In comparison. The owner subsequently accepted the broader round with the delay exception recorded below and returned control for the final Android verification. The historical pilot record is preserved; no fresh per-task result is inferred from general approval.

At that checkpoint the clickable review mirror matched the fragment (SHA-256 `d4893398ccd29916faddef05d7a0c97837dca3fe7ffaf62e3d94690261f2ca1e`, 332,655 bytes). Source checks passed: DUX-01 143 assertions, frozen DUX-02 checks, DUX-03 1,200 assertions/78 renderers, DUX-04 956 assertions, ten isolated native host tests, proof-only TypeScript, script syntax and whitespace. The current post-delay artifact and counts are recorded below. No `apps/`, `backend/` or `contracts/` change is authored by this UX round; Gemini's concurrent work remains separate.

No first-time participant, complete product-native flow, TalkBack speech/reading-order traversal, full keyboard-focus traversal, iOS or production FLAG_SECURE/key purge/sync/provider validation is inferred. The native proof is deliberately a smaller representative task/content slice than the full prototype. Those omitted capabilities and actual API/domain mappings retain DUX-05/implementation acceptance gates.

Round acceptance also requires the actual owner outcome, reviewed captures, verified post-pilot font/display/package cleanup and an explicit bounded decision with remaining evidence limits. Those records now appear below and in the final acceptance.

## Final owner feedback and delay correction

The owner subsequently accepted the broader DUX-04 and identified one delay interaction problem. Choices could not be clearly undone, while Keep original schedule left the screen immediately and Apply day change required a separate action. This is recorded as DUX04-18 with the owner's actual report. It does not convert the earlier incorrect/inconclusive task observations into passes.

The correction defines reversible draft choices, Reset changes that stays in the editor, explicit Save changes and Cancel changes that both return to Today, and native Skip. Reset/cancel preserve the latest saved schedule and all older pending state. An unchanged or unresolved draft cannot save. The new host tests failed against the preceding proof and pass after correction. The current full-sample checks pass 968 assertions, the existing detailed checks pass 1,200, and 12 native host tests pass. Frozen DUX-01/DUX-02 and proof-only TypeScript checks also pass.

The subsequent focused full-sample retention/skip checks bring the detailed harness to **1,220 assertions** across 78 renderers and 12 tasks, with zero runtime errors. The delivered mirror contains 334,147 bytes and SHA-256 `2f64f44e4f8492511cdf4ac72880cbabeff674c13750770c87d76f14da76bd90`. These later counts supersede the earlier snapshot counts only for the current artifact.

The earlier owner proof `49e78…` was removed and its `pilot-cleanup.json` verifies original font 1.0, unchanged resolution/density, proof absent and unchanged production package. The delay revision builds separately with APK SHA-256 `6af1f6a8251db05f83fc4887d0543ab3a6cd49f7b2cb487f67822101851e9cbd` and proof source SHA-256 `04e1894e2491bfe53d74a375c4c6233de0e98c475d1e9ab22670923631c48aad`.

Its first device attempt `run-20261214T030737Z` was rejected by Android with INSTALL_FAILED_USER_RESTRICTED before any screen or journey case. Cleanup passed and the proof was absent. This failed attempt demonstrates no physical result for the revised delay interaction. The later authorized retry below resolves the installation blocker; the failed receipt remains preserved.

## Final corrected-delay Android receipt and closure

Receipt `.local/dux04-android/run-20261214T033322Z/results.json` is **PASS**, using the unchanged corrected APK and proof source hashes above. The actual handset is Redmi model 23090RA98G, Android 16/API 36. This is a focused regression, not a rerun of all earlier cases.

| Case / journey | Actual result |
| --- | --- |
| Case 04, delay at font 1.0 / full frame | PASS, actual 406.67dp frame, 23 native measurement records |
| Case 09, delay at font 2.0 / 360dp frame | PASS, actual font 2.0 and constrained 360dp frame on the same handset, 23 native measurement records |
| Undo / Reset / Cancel | Undo shortening restores the unresolved conflict and disables Save. Reset clears minutes and shorten/skip choices while remaining in the editor. Cancel returns to Today with zero writes, no shift and no pending change |
| Save once | Exactly one write and device-local pending state; flexible walk 12:30–13:30, museum booking remains 13:30–15:30; returns to Today |
| Preserve saved work / Skip | Reopening, Reset and Cancel preserve the earlier saved shift and pending state. Skip remains a draft until Save, then exactly the second write marks the activity Skipped and retains history without moving the museum |

All **46 measurement records** pass without trailing-whitespace overflow exceptions. Normal and 200% control captures, plus saved and skipped outcomes, were visually inspected. Eight enabled opaque flat control samples pass with minimum measured contrast **14.800:1**. This sample excludes disabled controls, antialiasing, imagery and full-screen accessibility. A system overlay is excluded from the product assessment; raw captures stay ignored and no overlay content is published. The final physical journey exercises Cancel; hardware-Back cancellation remains covered by the passing native host test, not an additional physical claim.

The runner's final cleanup verifies original font **1.0**, physical size **1220×2712**, physical density **480**, proof package absent, production package unchanged and no cleanup errors. No global security or notification setting was changed. Build projects, APKs, raw captures and diagnostics remain ignored; the build workspace with dependency junctions is retained safely.

The current source checks were rerun at **968 DUX-04 assertions** and **1,220 DUX-03 assertions / 78 renderers / 12 synthetic tasks**, with zero runtime errors. The unchanged proof source reuses the previously passing 12 host tests and isolated TypeScript check. No owner retest of the final delay labels is invented. The Architect closes this bounded round in the [final acceptance](dux-04-acceptance.md), retaining DUX04-06 and the named participant/accessibility/product-integration gates. DUX-05 is next and has not started. Gemini's B2 implementation continues independently.
