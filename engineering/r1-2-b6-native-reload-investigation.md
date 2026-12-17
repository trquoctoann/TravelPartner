# B6 ADR-009 narrow native reload investigation

2026-12-17. Implementation evidence, not independent acceptance. See the [remediation ledger](r1-2-b6-remediation-evidence.md) and [ADR-009](adr/009-process-local-draft-continuity.md).

## Observed sequence

Source `82b071a`, standalone SHA256 `b574a253ca9824780db49490e7fd84ceef57bed516ffce76ae30c6a51c79f4ff`, retained the latest of 24 native edits through a real font reload in the same process. Native diagnostics reported two runtime attachments, one acknowledged handoff and one lawful hydration. The initial route returned instead of the editor; reopening the checklist matched its latest text digest. This was a context failure, not full continuity acceptance.

Source `bbad47a`, standalone SHA256 `9a0cbf99410ffc5ec8722615df3e7c7f7b1a21144e44d5aa477640061fed96d0`, added one-use semantic editor restoration. The first three repeated changes (1.45→2→1→1.45) detached the original native input, reopened the editor automatically and matched the latest of 24 delivered edits each time, with selection24/24 and unchanged PID. Focus was false and remains a failed/unfinished input requirement. The fourth change to2 destroyed the React surface and did not restore the editor. Every attempt remains in the ignored `native-font-series-082940314398` receipts and `font-series-082940314398.json`. These are accessibility edits, not human IME composition or effective glyph-scale proof.

## Native failure and isolated reproduction

The actual process error chain identifies `ConcurrentModificationException` in `expo.modules.kotlin.jni.JNIDeallocator.deallocate`, called from Expo `RuntimeContext.deallocate` / `AppContext.onDestroy` / `NativeModulesProxy.invalidate` / RN `ReactInstance.destroy`. ReactHost reports a failed reload, destroys the context and clears attached surfaces; the Activity/process remain alive with a blank product window. The failure occurs during old-runtime teardown, before a new runtime can hydrate.

Locked package `expo-modules-core` is2.2.3. Its unmodified `android/src/main/java/expo/modules/kotlin/jni/JNIDeallocator.kt` has SHA256 `db55b2fc44170b07ef5147a1c54df0596b488cfe250e1ba1ab3cd0c42cb44a67`. Inside its anonymous destructor Thread, `synchronized(this)` locks the Thread. `addReference`, `deallocate` and `inspectMemory` lock the outer JNIDeallocator. The collector can therefore remove a registry entry while teardown iterates the same LinkedHashMap.

An isolated [host JVM probe](../tools/b6-android-probe/jni_monitor_probe.py) compiled the actual locked Kotlin file and actual DoNotStrip annotation, using the existing Kotlin1.9.25 compiler/JDK17. It retained four strong referents and explicitly enqueued a later phantom reference during close. Original source: `ConcurrentModificationException`, collector mutation during close=true, collector blocked on owner=false. A separately generated ignored diagnostic copy changing only the collector monitor to `this@JNIDeallocator`: no exception, mutation during close=false, blocked on owner=true. Corrected-copy normalized UTF-8/LF SHA256 `3e9b03e8c3dad5e6dbb251034be0be3d858db8ae8ab385151e44a768199134cd`. These are deterministic host concurrency observations, not a patched-product or physical result. Neither dependency source nor package/lock files were changed.

## Bounded product recovery under test

Keep the existing ReactHost reload and its acknowledged process RAM transfer. Observe completion of the actual reload task. If the old runtime survives a failed reload, unfreeze its editor and defer safely. If RN has finished teardown with no active replacement context, recreate the Activity once through public Android lifecycle APIs, retaining only the already acknowledged native RAM handoff. The new renderer still performs ordinary fail-closed bootstrap before hydration. Bind the new secure Activity so selection/scroll restoration targets its current surface. This changes no SDK/dependency, domain, queue, authentication or storage contract, and retries no Save.

For native input focus, RN0.76 ReactEditText deliberately makes ordinary `requestFocus` a no-op. Use its existing `requestFocusFromJS` entry point when restoring a previously focused React input; retain the regular method for ordinary EditText. Final physical focus/IME/repeated-font proof is required.

The recovery is not yet certified. A failed recovery remains a core blocker. If reliable continuity cannot be demonstrated inside the locked architecture, ADR-009 requires returning the narrow failure and a concrete alternative to the Architect; it does not authorize silently patching/upgrading the SDK or claiming success from the isolated corrected copy.
