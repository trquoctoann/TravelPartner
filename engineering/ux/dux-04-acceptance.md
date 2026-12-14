# DUX-04 — Final Round Acceptance

2026-12-14, Asia/Bangkok. **ACCEPTED — COMPLETE** for the bounded design/prototype usability round, owner pilot and representative Android verification defined in the [protocol](dux-04-usability-protocol.md).

The owner accepted the broader round and requested consistent delay controls. The Architect accepts the corrected interaction after the final Android checks below. Original task errors and inconclusive observations remain in the [pilot record](dux-04-owner-pilot.json). The latest delay correction has automated native verification and has not received a separate owner retest. This decision follows the owner's request to finish the round using those checks.

## Accepted interaction

The original Monochrome Journeys revision 3 layout and palette, Wayfold identity and DUX-02 system-font/component direction are retained. The [correction specification](dux-04-interaction-refinements.md) supersedes the corresponding detailed DUX-03 interactions.

| Area | Accepted behavior |
| --- | --- |
| Route comparison | Overview identifies the Current route. In comparison means membership of a two-idea comparison. Browsing/comparing preserves the adopted plan. Duration and traveler/cost denominators remain explicit |
| Places and Plan | Saving Must-go does not schedule a visit. From a selected Plan day, choosing a place retains that day/visit and opens time entry directly. A valid ordinary add saves once with inline validation and unknown-data warnings |
| Delay | Choices edit a reversible draft. Reset clears choices and stays in the editor. Save changes writes once and returns to Today. Cancel changes returns to Today without a write. Back uses the same cancellation path, covered by the native host test |
| Skip and protected work | A flexible activity becomes Skipped only after Save, with its history retained. The fixed booking stays at its original time. Reset/cancel never revert an earlier saved adjustment or clear older pending work |
| Recovery | Each pending change has its own scope/state, including a head needing review, a dependent waiting item and independent work. The fixture loader is absent from product UI. Old previews cannot be forced through |
| Accessibility corrections | Stable focus/input, associated form errors and announcements, explicit action labels, actual large-text navigation reflow and measured representative control bounds. Current native design retains the accepted contrast roles |

## Final delay receipt

The unchanged corrected APK was reused with verified source/artifact hashes.

- APK SHA-256 is `6af1f6a8251db05f83fc4887d0543ab3a6cd49f7b2cb487f67822101851e9cbd`.
- Proof source SHA-256 is `04e1894e2491bfe53d74a375c4c6233de0e98c475d1e9ab22670923631c48aad`.
- Receipt `run-20261214T033322Z` is **PASS**, with two completed cases and three scripted journeys on the same physical Redmi, Android 16/API 36. Normal font 1.0 uses its 406.67dp frame. Font 2.0 uses a 360dp constrained frame on that handset.
- Both cases passed 23 native measurement records each. No trailing-whitespace overflow exception was recorded for these cases.
- Undoing shortening restored the unresolved conflict and disabled Save. Reset cleared delay/shorten/skip, remained in the editor and retained zero writes. Cancel returned to Today with zero writes.
- Save produced one write, a 12:30–13:30 flexible walk and the unchanged 13:30–15:30 museum booking. Later Reset/Cancel preserved that saved result and pending state. Skip remained a draft until the next Save, producing exactly the second write and a visible Skipped activity.
- Normal/200% control captures and saved/skip outcomes were visually inspected. System overlays remain excluded from the product assessment and raw captures stay ignored. Eight enabled opaque control samples have a minimum measured contrast of **14.800:1**. Disabled controls, antialiasing, photos and a complete accessibility audit are outside that raster sample.

The earlier install-rejected attempt remains failed before any case. It is preserved in the [evidence](dux-04-evidence.md), alongside all earlier Android and owner-pilot receipts.

## Verification and cleanup

The current full-sample checks were rerun with **968 assertions** in verify-dux04 and **1,220 assertions / 78 renderers / 12 synthetic tasks** in verify-dux03, with zero runtime errors. The unchanged proof source reuses the already passing **12 native host tests** and isolated TypeScript result. DUX-01/DUX-02 frozen checks remain valid.

The final native runner verifies font restored to **1.0**, original physical resolution **1220×2712**, density **480**, proof package absent, production package unchanged and no cleanup errors. It changes no global security/notification setting. Generated projects, APKs, diagnostics and raw captures remain ignored. The dependency-junction build workspace is retained safely.

No product application code, B2 file, commit or push is part of this completion. The owner-approved concept remains unchanged.

## Evidence limits and next gate

DUX-04-18 is resolved at the source/host/physical proof layer. DUX-04-06 remains an explicit evidence limit. General owner approval does not supply fresh task metrics, a new duration-comprehension answer or first-time-user success rates.

First-time-user testing, full TalkBack speech/reading-order and hardware-keyboard traversal, human IME/rapid-typing reliability, iOS, actual security/purge/sync/provider behavior and complete product-native coverage retain their applicable gates. In particular, the final delay device run exercises Cancel rather than an additional hardware-Back journey. The host test covers Back cancellation. Earlier representative hardware Tab/Enter focus results are recorded separately.

**DUX-05 is the next UX stage**, with a bounded Design-ready implementation handoff, exact production component/domain/sync mapping and explicit remaining native/participant checks. It has not been started by this acceptance. R1.2-B2 continues independently with Gemini.
