# DUX-02 proof boundaries

These tools validate the selected component foundations. They do not register a new production screen or replace the existing application UI.

## Host proof

From `apps/mobile`, run:

```powershell
node node_modules/jest/bin/jest.js --config ../../engineering/ux/proofs/jest.config.cjs --runInBand --watchAll=false
```

The host renderer exercises existing `ScalableText`/`ActionButton` properties and dispatch guards. It cannot measure Android text or touch bounds.

## Isolated Android proof

From the repository root, with the existing Android SDK, Java 17 and installed mobile dependencies:

```powershell
node engineering/ux/proofs/build-android-proof.cjs
backend/.venv/Scripts/python.exe engineering/ux/proofs/run-android-proof.py --device <current-paired-endpoint> --smoke
backend/.venv/Scripts/python.exe engineering/ux/proofs/run-android-proof.py --device <current-paired-endpoint> --bounded
node engineering/ux/proofs/inspect-android-proof.cjs .local/dux02-android/<completed-run-folder>
```

`--bounded` uses one installation for 14 cases: seven states at normal size/full width, ready/busy/conflict at 1.45 and 2.0 in a 360dp frame, then a normal-size dark sample with native Tab/Enter and held press. Omitting `--bounded`/`--smoke` selects the longer 35-case light matrix. For shorter, explicit checks, use `--smoke --modes ready busy conflict --font-scale 2.0 --viewport 360`. Add `--appearance dark --interaction` for a one-context interaction check. Record the actual selected cases; an interrupted matrix is not a complete matrix pass.

Use `--focus-pair` for a two-appearance ready/Tab/Enter/held-press regression in one installation. The inspector records opaque raster colors, allows at most one 8-bit channel level of raster rounding, independently checks actual contrast, and verifies visible focus pixels. It exports component-only ready crops. It does not evaluate antialiased edge pixels as foreground text, photographs, system overlays or full-screen accessibility. Raw phone captures remain ignored; only manually checked synthetic crops should be shared.

Use the device owner's current endpoint, never a saved endpoint or pairing code. The runner requires permission to install its synthetic APK, inject test input and temporarily change font scale. It restores the original font scale and removes its APK in `finally`; inspect the report's cleanup result before considering a run complete. An installation/permission failure is a validation blocker, not a component failure.

The builder snapshots accepted source `05c6435ae074e9264faecb04546e5e4ea59f5b19` and adds only the proof screen and selected tokens in an ignored, short-path workspace. It reuses the existing pinned dependencies, bundles JavaScript for offline execution and creates package `com.travelpartner.dux02proof`. It neither prebuilds the production directory nor overwrites `com.travelpartner.mobile`. The test window stays awake only while foregrounded. All generated projects, APKs and raw reports stay under ignored `.local/`.

`Dux02AndroidProof.tsx` uses the real existing `ScalableText` and a separate presentation-only `ProofButton` that expresses the proposed component specification. It is not evidence that the current production `ActionButton` has already acquired the proposed appearance, 52dp minimum or opaque busy style. Runtime diagnostics and UI Automator provide actual native dimensions, font scale, disabled state and synthetic action counts. Width 360 is a constrained component frame on the same phone, not another physical handset.

The proof's focus adapter observes native hardware focus tags emitted by the pinned RN stack; it removes its listener on unmount and never dispatches an action or fakes accessibility focus. This was necessary because generic `Pressable.onFocus` did not draw the ring on the test handset. See finding A05 and its corrected-APK regression in the Android record. The later production mapping must review ownership inside existing shared primitives; this proof is not a global application subscription.

Screenshot capture is deliberately enabled for synthetic data. The production security plugin/FLAG_SECURE, accounts, storage, API and sync paths are not included or modified. Synthetic locked/offline/conflict states validate presentation and action contracts only. They do not prove native authentication, data purge, sync or R1.1 release accessibility acceptance. Actual application integration, assistive-technology observations and representative-user recognition retain their later gates.

No application code, dependency upgrade, Git commit or push is part of these proofs.

## DUX-04 representative task proof

The separate `Dux04AndroidProof.tsx` evaluates bounded full-screen content and native actions under the accepted design. It does not register production screens or implement all 77 prototype renderers. It uses accepted native source `05c6435`, current pinned dependencies, the original photo and DUX-02 tokens. Native diagnostics write only synthetic layout/state into this proof's private sandbox; no account/provider/sync data is used.

```powershell
node engineering/ux/proofs/build-dux04-android.cjs
backend/.venv/Scripts/python.exe engineering/ux/proofs/run-dux04-android.py --device <current-paired-endpoint>
node engineering/ux/proofs/inspect-dux04-android.cjs <completed-ignored-run-folder>
```

`--rebuild` on the builder reuses only the verified recorded `.local/d4p*` project and compares copied source bytes. Builds use offline Gradle/dependency caches. Never recursively delete that project tree: its dependencies are junctions into the real installed workspace.

`--smoke` limits the matrix. `--start-case N` records a suffix after an interrupted attempt; skipped cases are not fresh passes. Preserve the earlier successful case records and APK hash if combining coverage. Android line advance may include trailing whitespace: the runner records these separately for image review, not as automatically proven visible fit. Non-whitespace overflow and small measured controls fail.

`--leave-for-pilot` keeps a passed proof at the original text size for an agreed participant session. It deliberately records pending removal; do not claim full cleanup until this command is completed after the participant returns control:

```powershell
backend/.venv/Scripts/python.exe engineering/ux/proofs/cleanup-dux04-android.py --device <current-paired-endpoint> --report <completed-ignored-run-folder>/results.json
```

Do not automate or capture the phone while the participant is attempting a task. Read synthetic diagnostics after they report completion, and record self-report separately from the device end state. The [DUX-04 protocol](../dux-04-usability-protocol.md) defines unprompted tasks, assistance, outcome and remaining first-time/native accessibility gates. Raw phone captures stay ignored; only reviewed synthetic content crops may be shared.

For the owner's final delay correction, `--delay-only --case-ids 4 9` records normal and 200% delay screens plus the bounded undo/reset/cancel/save/skip journey. Other journeys are explicitly omitted from that receipt. It checks zero writes on reset/cancel, retention of an earlier saved adjustment, and a skipped activity only after Save. Omit `--leave-for-pilot` to remove the proof automatically after the run.

Use `inspect-dux04-android.cjs <completed-run-folder> --delay-only` for that focused receipt. It inspects top/bottom captures, counts each control once per case, retains the minimum five enabled-control samples and requires the revised Reset/Shorten/Skip/Cancel controls. Disabled controls and system overlays are excluded. See the final acceptance for the exact outcome and remaining evidence limits.
