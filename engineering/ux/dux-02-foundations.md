# DUX-02 — Native Foundations and Component States

Completed 2026-12-11. **ACCEPTED — COMPLETE for bounded component foundations**, with [Architect acceptance](dux-02-acceptance.md) and [physical Android validation](dux-02-android-validation.md). This is not production implementation or Design-ready. Gemini's execution-domain work remains separate. DUX-01 stays accepted and frozen at Monochrome Journeys revision 3.

## 1. Concrete package boundary

Deliver a source-derived token dictionary, component/state contract and feasibility record for the existing Expo 52 / React Native 0.76.9 / Paper 5 stack. First implementation handoff will focus on Trips + Overview after the applicable DUX-03/04/05 gates. Today/Ripple/Disruption details remain coordinated with R1.2 B1–B5. This package does not change production app code, native fonts/icons, dependencies, storage/sync, API or approved DUX-01 source.

Initial artifacts:

- [Token extraction, resolved semantic roles and contrast audit](dux-02-tokens.json), including the SHA-256 of the accepted CSS source; the original extraction is retained alongside the resolutions.
- [Component/state study](prototypes/dux-02-components.fragment.html), a separate synthetic browser sample. It does not replace or load into the frozen DUX-01 builder.
- [Verification and native mapping record](dux-02-evidence.md), [source/DOM verifier](prototypes/verify-dux02.cjs) and [host-renderer proof](proofs/dux-02-native-feasibility.test.tsx). These are design/host artifacts, not a production component library or Android pixel evidence.
- [Physical Android record](dux-02-android-validation.md) and [reproducible isolated proof](proofs/README.md): actual component bounds, font scaling, raster/state observations and corrected hardware-focus evidence; production integration remains separate.

## 2. Tokens and decisions

The 16 paired light/dark color values in `dux-02-tokens.json` are extracted directly from the selected prototype. Main surfaces remain white/charcoal with restrained warm identity detail. Brand apricot `#FB9441` belongs to the existing Wayfold mark; it does not become the primary CTA or general selected-state color. The rejected Warm Journeys and small-control styles remain excluded.

Reference geometry: content padding 22; panel radius 22; field radius 14; pill buttons; primary minimum height 52; fields 50; day selectors 62; navigation 58. These are prototype reference values, not automatic CSS-pixel-to-dp production assignments. Native dimensions remain adaptive and content-driven.

**Typography decision:** retain the app's explicit Android `sans-serif` and system-font contract, `ScalableText`, scaling enabled up to 2 and no fixed native line height. The DUX-02 study now uses its host system font with no remote font import, matching the implementation strategy rather than pretending a downloaded Poppins web font is native. Poppins remains unchanged in the frozen DUX-01 reference and identity history. No production font family, asset, SDK or dependency changes. Proposed new-component weights remain 400/500; existing app weights are not globally rewritten. Browser system glyphs vary by host; 18 host-renderer checks verify retained primitive properties, not actual Android glyph parity.

**Contrast decision:** reuse existing palette entries. Warning content uses `ink` on `orange-soft`; its warm `orange` icon retains severity identity. Interactive fields and unselected day controls use `quiet` for their essential border; structural separators keep `line`. No base palette color, layout order, spacing, radius or primary action color is changed.

**Button decision:** opaque primary action while busy, with loading mark/text and blocked repeat presses; unavailable action uses disabled styling plus a visible reason and recovery path. Pressed primary/secondary surfaces use existing neutral tokens rather than fading all content. Browser/platform focus is retained. Conflict offers Review conflict / Keep draft and retains its unresolved state; offline save never claims server confirmation.

Dark values have a bounded native component/interaction sample, not full native dark-mode acceptance. Preserve semantic surface/text pairs; an accent, warning, selected state and error are distinct meanings. Labels/icons accompany all semantic colors.

## 3. Component/state contract

| Family | Required behavior/state | Native mapping and checks |
| --- | --- | --- |
| Primary action | Rest, pressed, focus, loading, unavailable. Busy stays opaque with mark + Saving text; disabled is distinct and explains why. Repeated save blocked; choosing the missing planning day restores eligibility. | Existing ActionButton busy/disabled semantics verified. Future UI mapping must retain full busy contrast and map minimum height from current 44 to proposed 52; no fixed height. |
| Secondary action / row | Original neutral treatment; explicit verb or destination, full-row hit area, chevron for navigation. Press feedback is transient. | Single accessible action per row; no nested Pressables and no parent/child double dispatch. Preserve native focus. |
| Trip card | One clear opening action, trip identity/phase and real summary; secondary menu has its own non-overlapping target. | Cards do not silently finalize/change route. Source ownership and local pending overlay remain unchanged. |
| Field | Label, current value, helper/error text, focused/invalid/disabled states; no reliance on placeholder alone. | Keyboard/insets and long Unicode values; preserve draft on validation failure. Essential field identification cannot depend only on a faint border. |
| Selection / day | Explicit day/date/context, selected indicator and unselected label; selected state is also exposed semantically. | Minimum effective touch area; reflow long labels/large text. Relative days stay relative until dates exist. |
| Navigation | One active bottom bar at a time, icon + label, selected state and correct back stack. | Safe-area accommodation and reflow; no clipped labels or nested global/trip bars. |
| Sync status | Small consistent inline status for synced/pending/offline/conflict; a details link only when actionable. | Offline is not a generic error or permission denial. Distinguish local save from server confirmation and preserve drafts. |
| Warning / error / conflict | Explicit severity, readable text and next action. Red remains visible; conflict requires review. | Accessibility announcement/reading order; no color-only distinction, misleading success or implicit conflict overwrite. |
| Locked / revoked | Protected content hidden before render; reauthentication or existing recovery action only. | Reuse ProtectedRouteGate/security contract. A browser lock sample is not proof of FLAG_SECURE or data purge. |
| Empty / loading | Clear explanation/next action; reserve meaningful layout where useful. | No fake data, empty screen that resembles failure, or fabricated completion percentage. |

Use a 48dp effective native touch target, with non-overlapping hit slop where the original visible icon/filter is smaller. Preserve the visual shape and check actual layout bounds rather than enlarging every icon. This follows [Android accessibility guidance](https://developer.android.com/guide/topics/ui/accessibility/apps#use-large-simple-controls); it is not a claim that the current prototype's CSS sizes satisfy native targets.

## 4. Audit resolutions and retained validation limits

The audit calculates WCAG relative-luminance contrast for opaque flat pairs. Normal text target: 4.5:1; essential authored control/state cues: 3:1. These targets and their exceptions come from [text contrast](https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html) and [non-text contrast](https://www.w3.org/WAI/WCAG22/Understanding/non-text-contrast.html). A decorative separator need not meet the essential-control target; a visible text/icon cue can identify a control without a bounding border.

| Finding | Computed source evidence | Planned bounded resolution / status |
| --- | --- | --- |
| DUX02-A01 — Light warning text | Original orange text: 4.402:1. Resolved ink text: **14.475:1** light / **11.298:1** dark on the same warm surface. Orange icon remains above the 3:1 non-text target. | RESOLVED in DUX-02 tokens/study; frozen DUX-01 and app untouched. |
| DUX02-A02 — Faint line as essential control cue | Decorative line retained at 1.217/1.658. Resolved field border: **4.574:1 / 7.361:1**; day border: **4.993:1 / 8.815:1**. | RESOLVED at component level with quiet token, labels and selected semantics. Integrated controls and first-use recognition retain their UI/DUX-04 gates. |
| DUX02-A03 — Font/native mismatch | Remote font removed; current family/scaling retained, checked in host renderer and physically at 1/1.45/2. Native sample glyphs/reflow inspected. | RESOLVED for component foundations; no font migration. Full-screen integration remains later work. |
| DUX02-A04 — First-use recognition and targets | Clear labels, distinct busy/unavailable states, reason/recovery, row chevrons and selected-state semantics. Native ready primary measured 52/56.67/63dp at 1/1.45/2. | Component obligation addressed. Actual first-use recognition remains OPEN under DUX-04; no representative-user result is invented. |
| DUX02-A05 — Hardware focus appearance | Initial native Tab/Enter worked but generic onFocus produced no visible ring. Separate proof now observes the pinned native hardware-focus tag; two-appearance focus/press raster regression passes. | RESOLVED in the feasibility proof. Later production mapping must own visible focus within shared primitives; not just a semantic focused flag. |

Other audited flat text pairs pass the stated normal-text target: primary, secondary, secondary-on-muted, primary action, navigation/selected navigation, error and information text. This excludes image overlays, opacity, custom focus indicators, disabled states, actual font rendering and screen-reader behavior; it is not blanket accessibility compliance.

## 5. Native feasibility and subsequent work

| Check | Current evidence | Next action |
| --- | --- | --- |
| Existing stack/primitives | Source + 18 passing host-renderer tests of current ScalableText/ActionButton; pinned Expo/RN/Paper unchanged. | Existing primitives can own the mapping. Current blue token values, 44 minimum and shared disabled opacity need bounded style adaptation in the later UI batch, not a second theme authority. |
| 360dp / 407dp and 100/145/200% text | Six mocked combinations plus physical 406.67dp/1 and 360dp/1.45/2 component observations, glyph samples and measured reflow. | Validate actual integrated screens. Prior R1.1 physical 200% deferral is preserved; this is an isolated component sample. |
| Touch/focus/pressed/loading | Native action guards, adaptive dimensions and opaque busy rasters pass. Hardware-focus visual finding corrected and checked with Tab/Enter/held press in both appearances. | Map into existing shared primitives in the UI batch, including a verified focus adapter for the pinned stack. No production primitive was silently fixed. |
| Light/dark | Extracted contrast pairs plus native primary/state samples and light/dark focus regression. | Light first for handoff; full-screen native dark support still needs its integration gate. |
| Offline/conflict/lock | Synthetic content states tied to existing contracts. | Validate actual route gates, local writes, pending overlays and draft recovery during the assigned UI batch. |

DUX-02 token/component mapping and bounded source/host/device feasibility are accepted and complete per the owner's brief. This is not production UI implementation or Design-ready. DUX-03 completes screen details, DUX-04 records representative usability/full native accessibility evidence, and DUX-05 creates the implementation handoff, carrying the mapping deltas above. None reopens DUX-01 or authorizes redesign implementation by Gemini's domain batch.

## 6. Initial verification

2026-12-11: token JSON parsed and its source SHA-256 matched unchanged selected CSS; 16 theme pairs and 10 flat-color combinations were evaluated. Component JavaScript syntax passed. A JSDOM exercise covered ready/busy/invalid/offline/conflict/locked states, text/layout state updates, validation blocking, draft input, loading completion, selection/navigation indicators, lock visibility and host-state restoration. No network/storage/authentication call is made by the study. Local artifact links, UTF-8, conversation/source byte identity and repository hygiene checks passed.

The initial six-mode Poppins study above is historical. [Refinement evidence](dux-02-evidence.md) and the [Android record](dux-02-android-validation.md) supersede its open A01–A03 dispositions and add the resolved A05 focus finding. Browser pixel layout, full application accessibility and representative-user tasks are not certified by this package. See the final acceptance decision.
