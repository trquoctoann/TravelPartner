# DUX-02 — Physical Android Validation

2026-12-11. **COMPLETE — bounded component validation accepted by the Architect.** See the [acceptance decision](dux-02-acceptance.md). Production integration and full-product accessibility retain separate gates.

## Scope and provenance

The approved Monochrome Journeys revision 3 layout and all 16 base light/dark palette pairs remain frozen. This validates the component adaptation, not a new product screen or production implementation.

- Physical device: Redmi Note 13 Pro+ 5G (`23090RA98G`), Android 16 / API 36, 1220 × 2712 pixels, density 480, runtime width 406.67dp.
- Initial/final font scale: 1.0. ADB requested 1.45 and 2.0; native runtime reported approximately 1.45 and exactly 2.0. This does not assert that every glyph doubles linearly. The 360dp frame is constrained on this handset, not a second device.
- Pinned native source: accepted `05c6435ae074e9264faecb04546e5e4ea59f5b19`, Expo 52 / React Native 0.76.9, Hermes and `newArchEnabled=true` retained. Concurrent Gemini execution-domain changes are excluded.
- Separate package: `com.travelpartner.dux02proof`. Synthetic data only, no account/API/storage/sync path. `com.travelpartner.mobile` was absent on this phone and its absence was preserved.
- State/font APK SHA-256: `892f80b7b7db46bd474087777b2ec4b80ac069b9b701c948b74dd5ca1a67a3e1`; proof source `ea9a791634424d4c8b04448186f84def779f0a942e45ba000faeb416b38b65a0`.
- Focus-correction APK SHA-256: `268fe5870c4423ff8119006f8971e198cd9174f67017b8d4661625e2b8772c7c`; proof source `fc87e9444367bbe82807f31998ae717781d338ac627a91eb612aa0c5dab47fae`.

The separate screenshot-enabled package deliberately does not install the production security plugin. This leaves production FLAG_SECURE and security contracts untouched. Its window stays awake only while foregrounded; the phone's global screen timeout is not changed.

## Run receipts

Raw artifacts are local and ignored under `.local/dux02-android/`; no pairing code or connection endpoint is stored in this engineering record.

| Receipt | Result | Verified observation |
| --- | --- | --- |
| `run-20261211T075207Z/results.json` | PASS — one smoke case | Actual 52dp primary target at 406.67dp/font 1.0; two taps start exactly one synthetic save. Font restored, proof removed, no cleanup error. |
| `run-20261211T075322Z/results.json` | INTERRUPTED — not a 35-case pass | Ten cases completed before the old foreground guard refused capture. No runtime crash appeared in the inspected Android Runtime log. Cleanup PASS. |
| `run-20261211T080242Z/results.json` | INTERRUPTED | Earlier bounded attempt hit the same guard. Not an acceptance receipt; cleanup PASS. |
| `run-20261211T080539Z/results.json` | **14 state/scale cases PASS** | Seven normal states; ready/busy/conflict at large scales; dark ready sample. Initial visual-focus finding remains recorded in `pixel-analysis.json`, superseded only for focus by the correction below. Cleanup PASS. |
| `run-20261211T081940Z/results.json` | INTERRUPTED | Host ADB socket error 10055 before case completion; not a component failure or acceptance receipt. Cleanup PASS. |
| `run-20261211T082121Z/results.json` and `pixel-analysis.json` | **Two appearance regression cases PASS** | Corrected APK: Tab/Enter, held press, **both visible focus rings**, raster inspection and cleanup PASS. |

The earlier install attempt was refused by device permissions before installation; it is an environment blocker, not a component finding. The owner subsequently enabled device test permissions. No application code has been changed to work around these permissions.

## Completed observations

- Ready, busy, unavailable, invalid, offline, conflict and locked passed at 406.67dp/font 1.0. Ready/busy/conflict passed at 360dp with actual 1.45 and 2.0 scales. Measured title/action/status lines fit their recorded native boxes; lower content remained reachable by scrolling.
- Ready primary heights: **52 / 56.67 / 63dp** at scales 1 / 1.45 / 2. Ready day heights: **62 / 70.67 / 85dp**. No fixed-height truncation was introduced. Native images inspected include Vietnamese diacritics, Japanese sample and VND amount; this is not certification of every script or screen.
- Busy/unavailable are native-disabled; double taps do not write. Ready double activation starts one save. Day selection restores eligibility; valid input clears error. Keep draft retains conflict, offline describes device-local storage, and the lock sample hides form.
- Thirteen non-locked state/font primary rasters plus two corrected-APK appearance samples were inspected. Busy fill matches ready fill and opaque label pixels remain. Actual enabled primary flat-pair contrast is at least **13.885:1**. Unavailable dimming is recorded separately and excluded from the enabled-text target.
- This phone's primary fill raster differs from the specified RGB by one 8-bit level per channel: light `#292b29` versus `#282a28`, dark `#efefea` versus `#f0f0eb`. The inspector records actual values, permits at most 1/255 per channel and independently checks actual contrast. It never changes the palette or treats antialiased edge pixels as foreground text.
- Corrected APK: native Tab reaches the primary, Enter activates it, a focus ring is visible, and held press uses the specified neutral feedback in **both appearances**. The test never injects focus or actions into React state.
- Final cleanup: font **1.0**, size/density unchanged, proof uninstalled, production-package absence retained, **no cleanup errors**.

## Finding and correction

**DUX02-A05 — resolved.** The initial sample exposed keyboard focus and accepted Enter, but generic `Pressable.onFocus` styling did not draw the promised ring. Raster inspection correctly failed this check; semantic `focused=true` alone was insufficient.

The separate proof now observes the pinned stack's `onHWKeyEvent` native focus/blur tag through `DeviceEventEmitter` and `findNodeHandle`. ReactRootView/ReactSurfaceView supply this event on the current architecture. The listener changes presentation only, never dispatches actions or equates keyboard focus with accessibility focus, and removes its subscription on unmount. Corrected light/dark native and raster checks pass. No RN patch, new native module, dependency upgrade or application-code fix was made. The later UI batch must own visible focus inside existing shared primitives; this version-specific feasibility adapter is not an unreviewed global production subscription.

The runner now checks the focused native window, handles OEM resumed-field differences, and retries the specific temporary ADB-daemon/socket error with a limit. It refuses capture outside the proof. Gradle explicitly tracks external proof/token inputs so incremental APKs cannot silently reuse an old JS bundle. Existing production `ScalablePrimitives.tsx` still matches accepted source byte-for-byte, SHA-256 `c6039ae7e2b44cf5e1be3e7b2af9b36d14dd1300307454ec6c2e6f367f2e4fbb`.

Only manually inspected component crops should be shared; full phone captures can contain system overlays and remain ignored. Developer-permission and Do Not Disturb switches were operated by the owner; the runner does not claim to restore those switches. Font/display/proof-package cleanup is verified above.

## Retained limits

See [proof instructions and boundaries](proofs/README.md). This is a bounded component foundation, not production UI, authentication/purge/FLAG_SECURE/sync proof, TalkBack acceptance, representative-user recognition, full native dark-mode support or Design-ready. Existing R1.1 physical 200%/platform deferrals remain; an isolated runtime-scale-2 sample does not validate every R1.1 screen. DUX-03, DUX-04 and DUX-05 retain their detailed-screen, usability/accessibility and implementation-handoff gates.
