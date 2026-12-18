# R1.2-B6 — Architect decision on locked-SDK lifetime guards

2026-12-18, Asia/Bangkok. **APPROVED FOR BOUNDED IMPLEMENTATION AND VALIDATION. NOT IMPLEMENTED OR ACCEPTED BY THIS DECISION.** Reviewed submission HEAD `1a4e14d55e9e51dfbfe7674f67b0be4443aa88f7`; application source `5239c65`, build HEAD `b53f692`. This decision resolves the permission dependency in B6-R1, not the renderer failure or B6 acceptance.

## Decision and scope

Approve the two semantic changes in the [submitted patch](patches/r1-2-b6-proposed-sdk-lifetime-guards.patch), following [the proposal](r1-2-b6-sdk-lifetime-remediation-proposal.md):

1. **Expo modules core 2.2.3:** the JNI collector must synchronize registry removal on the enclosing `JNIDeallocator`, the same monitor used by add/inspection/teardown.
2. **React Native 0.76.9:** retain the view's exact last cached spannable and atomically delete the tag's cache entry only if it is still that object. An old or never-cached view must not delete a replacement runtime's entry. Equal text in different objects is not ownership. Retain current-owner cleanup and the existing one-argument method/API.

These are narrow vendor-source backports within the locked versions. They are an explicit exception to ADR-009's original no-SDK-change implementation boundary, solely for these demonstrated lifetime hazards and their reproducible build plumbing. **No Expo/RN/Hermes version upgrade, dependency refresh, renderer switch, map work, removal of font reload, font cap or persistent draft storage is approved.** ADR-009's process-RAM/authentication/scope/Save/Cancel/purge contracts remain mandatory.

The proposal artifact remains historical. Implement readable, version/hash-locked patches in an owned dependency-patch location rather than applying a zero-context diff to arbitrary installed files. Preserve license notices. Required package-manager patch metadata/lockfile changes, native source-build integration and corresponding builder/CI checks are authorized within this scope. Do not stage `node_modules`, an AAR/APK, Gradle caches or raw receipts. Routine implementation choices meeting these conditions need no renewed approval.

## Basis and uncertainty

- Independent JVM execution of the actual locked Expo source reproduced `ConcurrentModificationException` with the collector mutating during close. The diagnostic outer-monitor copy blocked that mutation and closed successfully. [Expo upstream PR 35322](https://github.com/expo/expo/pull/35322) independently documents and fixes the incorrect collector lock; this is not authorization to upgrade to another Expo release.
- Independent isolated JVM tests of the exact RN setter/deleter/finalizer methods show both an old view and a never-cached view deleting a newer owner's entry under reused tag42. The proposed identity guard preserves the newer entry, including distinct equal-text objects, while current-owner and unrelated-tag cleanup behave correctly.
- The observed physical Disruption reload failed on the thirtieth change after 29 successful changes, with a native text-length NPE and lost input after manual recovery. The host cache hazard is demonstrated; the originating Java frame of that particular physical NPE is not available. **The cache guard is a justified bounded candidate fix, not a proven diagnosis of every native renderer crash.** Native reruns must establish the outcome.
- Proposed patch applicability was independently checked and applied only to an ignored diagnostic source copy. Installed dependencies retained all original hashes. No production SDK patch or APK was produced by the reviewer.

## Required reproducible integration

1. Check the three original file hashes from the proposal and resolved package versions before patching; pin the patch hashes and fail on unexpected source bytes. Fresh frozen-lockfile install must reproduce the patched source or fail visibly. Record original versus patched hashes, patch identity and toolchain.
2. Use a **source-built React Android 0.76.9 dependency substitution** to include the RN Java changes. The locked package contains its composite source-build settings. [React Native's source-build documentation](https://reactnative.dev/contributing/how-to-build-from-source) explains why npm source edits alone do not alter the normally consumed precompiled artifacts. Use the locked package's actual Gradle structure as authority; do not copy a current-version example blindly.
3. Keep Hermes at the exact locked RN-compatible revision/artifact. Declare whether it is consumed unchanged or rebuilt from its pinned revision; no nightly, unpinned download or engine switch. Record/check any required NDK/CMake/JDK versions against actual locked build requirements. Do not globally change Gradle/SDK configuration or bypass artifact verification.
4. Build Expo modules from the hash-verified patched source through existing native integration. No shadow duplicate classes, runtime reflection injection, DEX surgery or silently modified shared Maven/Gradle cache is authorized. A different prebuilt patched-AAR distribution route requires a concrete provenance plan for Architect review; it is not the selected default.
5. Make the native integration work after clean Expo prebuild and on the actual supported Android CI environment. A developer's locally edited dependency/cache or an optional unused patch is insufficient. Required workflow changes must keep the existing checks/security boundaries. Unsupported toolchain environments must be declared and must not emit an allegedly patched artifact.
6. Capture Gradle dependency resolution/task receipts, patched source hashes and the consumed React Android/Expo outputs. Verify actual compiled bytecode and final DEX contains the cache ownership check and outer-monitor behavior; mere class names or patch-file presence do not prove the guards. Bind both APKs and installed hashes to those outputs. Produce fresh standard and embedded standalone builds; old APKs cannot close post-patch native gates.

## Validation and stop conditions

Retain deterministic red/original and green/patched ownership/JNI regressions, including concurrent cache replacement, equal-text objects, null/uncached owner, current-owner cleanup and unrelated tags. Keep the installed-byte proof separate from these host seams.

On the owner-designated physical device in a new window, repeat the exact Disruption2→1 failure, then a declared sequence of **at least 60 consecutive real same-process reloads**, spanning all promised form families and bounded1/1.45/maximum/1 bursts. This is a regression protocol, not statistical proof of crash freedom. Every attempt must retain its outcome; verify latest delivered input/selection, focus/scroll/editor context, runtime replacement and actual effective text/layout behavior. A process restart/manual recreation, lost draft or blank surface is a failure, not a pass rescued by reopening the editor. Deliberate exceptional renderer recovery remains separately identified and tested.

Complete lock/unlock, Save/Cancel/busy atomic commit, stale callback/account switch/received revoke/scope invalidation, final security/bootstrap/offline/saved-work durability and the remaining B6 native matrix. Re-run final Today offline and online timing without changing targets or subtracting overhead. Preserve the fixed HTTP no-disk-cache policy and update/queue guarantees.

If the exact guards fail to build or the renderer still fails, retain a narrow failing receipt and refine the diagnosis. No repeated Activity fallback, longer timeout, queue reset, font cap, dependency upgrade or suppressed exception may be used to label the failed case successful. Complete unaffected authorized work and return the concrete remaining dependency. B6-R1 closes only after final physical continuity/security evidence and independent review; B6-R2/R3 retain their own gates.

The [next execution prompt/checklist](r1-2-b6-sdk-continuation-prompt.md) makes this authorization actionable. This decision performs no application/dependency fix, device action, commit/push, release or R1.3 start.
