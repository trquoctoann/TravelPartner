# DUX-02 — Contrast, Typography and Button-State Refinement Evidence

2026-12-11. Disposition: **ACCEPTED — COMPLETE for bounded component foundations**, including [physical Android validation](dux-02-android-validation.md) and the [final decision](dux-02-acceptance.md). Scope is the owner's requested refinement with approved layout/main colors retained; not production integration or Design-ready.

## 1. Decisions implemented

- All 16 extracted base light/dark palette pairs, the white/charcoal primary treatment and Wayfold identity colors are unchanged. Resolved roles select existing entries rather than introducing new hues.
- Warning text uses existing ink on the same warm surface; the warm icon remains. Fields and unselected days use the existing quiet border. Decorative separators stay faint. Twelve resolved foreground/background pairs meet their stated text/control targets in both appearances; ratios are calculated without rounding before comparison.
- The DUX-02 adaptation uses system typography and no external font request. Existing Android sans-serif, Unicode content, font scaling to 2 and absence of fixed native line height are retained. Poppins stays in frozen DUX-01; no app font package or runtime change.
- Buttons have distinct ready/pressed/focus/busy/unavailable behavior. Busy primary stays fully readable, includes loading mark/text and blocks repeat activation. Unavailable includes a visible reason, and selecting a day restores eligibility. Conflict retains review/draft semantics; offline feedback never claims server sync.
- Existing component groups/order, neutral surfaces, spacing, radii and primary geometry are retained. Explicit border-box sizing makes requested browser widths describe the outer frame. Added reason text is conditional state content, not a new screen or reordered layout.

## 2. Reproducible checks

From repository root:

```powershell
node engineering/ux/prototypes/verify-dux02.cjs
```

PASS: frozen DUX-01 hashes; independent relative-luminance calculations for 12 resolved pairs in light/dark; seven state modes; four layout settings; field validation, Unicode draft preservation, busy completion/repeat prevention, unavailable recovery, conflict/offline semantics, keyboard-focus destination and host-state restoration. The verifier checks that no remote font/API dependency or outline removal was added. This is source/math/JSDOM evidence, not pixel layout evidence.

From `apps/mobile/`:

```powershell
node node_modules/jest/bin/jest.js --config ../../engineering/ux/proofs/jest.config.cjs --runInBand --watchAll=false
```

PASS: **18 tests**, one suite, **9.414s**. Actual existing ScalableText/ActionButton components run in the existing React Native host renderer at mocked 360/407 widths and font scales 1/1.45/2. Checks cover retained system family, Unicode text, scaling flags, no fixed line height/text height/ellipsis, long action label, independent accessibility busy/disabled flags and blocked disabled/loading presses. No app source or standard Jest configuration is edited. The design proof has its own config and ignored cache.

The proof records the existing primitive's minimum height of 44; it does **not** claim that 44 satisfies the new 48dp effective-target goal. The selected primary reference is 52. A later UI assignment must map the selected geometry into that existing primitive.

## 3. Native mapping deltas

| Concern | Current app source | DUX-02 mapping for later UI implementation |
| --- | --- | --- |
| Font family/scaling | Explicit sans-serif, allowFontScaling, max multiplier 2 | Retain; no custom-font migration or remote font dependency |
| Palette | Existing blue production theme | Map selected neutral design through current shared tokens/theme in one bounded UI batch; B1 does not touch it |
| Busy visuals | Busy/disabled flags are separate; both currently use shared dimming | Keep busy primary contrast, loading label/mark, prevent repeats; reserve unavailable dimming for disabled state |
| Target geometry | Existing minimum 44 and adaptive padding | Map proposed primary 52, field 50, day 62 and effective targets >=48 without fixed heights; verify real bounds |
| Text weight | Existing components include heavier labels/headings | Use selected 400/500 roles for the assigned new component styles; do not globally rewrite existing app weights in this design task |
| Focus/keyboard | Browser/native focus contracts retained | Keep visible platform focus; verify actual native keyboard/reader behavior in the implementation/usability gate |

These are bounded implementation notes, not silently completed app changes. RN host-renderer tests do not prove Android glyph metrics, actual touch bounds, screen-reader announcements, native dark mode, lock security or representative-user recognition.

## 4. Frozen source and scope

Unchanged selected DUX-01 hashes:

- CSS: `622f53c871b2b90ef0e11c385d9c3a7331525c9d2001d651fb027db5d7f84625`.
- Canonical accepted fragment: `223390efae4bffefaaa4c4bd76ca629a6030135233f339f7e8ab3ee7ce4d15df`.
- Journey logic: `33d88b4d09f65a192e4333afe859e86e5176e409f4b2d198ddb930c1ee55cf3d`.

Only DUX-02 artifacts and UX status are updated. The subsequent owner-authorized device phase built an isolated synthetic APK, used ADB and restored font/display/proof-package state; exact receipts are in the Android record. No production app/backend/contracts/infra changes, services, dependency upgrades, commits or pushes. Pre-existing B0/B1 and owner work remains untouched. R1.1 physical 200% and other platform deferrals are preserved.

Parallel Gemini B1 domain changes appeared in the worktree during final checks. They were left untouched and are not included in this design acceptance or claimed reviewed. The shared UI primitives exercised by the host proof were not changed by this task.

## 5. Remaining gates

The requested DUX-02 refinement and bounded physical component checks are complete under Architect acceptance. The Android record documents 14 state/scale cases, then two light/dark regression cases after correcting visual focus in the separate proof. It distinguishes semantic focus, actual raster appearance and production mapping. DUX-03 completes screen/exception details; DUX-04 records new-user recognition/full native accessibility; DUX-05 supplies the bounded handoff. The actual app remains on its current UI until separately assigned implementation.
