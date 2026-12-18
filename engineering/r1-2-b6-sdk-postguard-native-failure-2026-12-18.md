# R1.2-B6 — Native failure after both approved SDK guards

2026-12-18, Asia/Bangkok. **B6-R1 REMAINS BLOCKED.** This is a concrete post-implementation failure, not a request to waive the60-reload criterion. The [approved decision](r1-2-b6-sdk-lifetime-decision-2026-12-18.md) was implemented in `db8bfb5bf7369495d875e5f56db56f146c1985a3`; the CI-only correction is `3c05b5e7c31029f33d22ff271871c2b31949baeb`. No further vendor semantic change is applied or authorized by this report.

## Artifact and guard proof

Physical standalone APK SHA256 is `4523ec25311cd0293ab225de014b38b3a96fc37caad272702f9bec3423fb3493` (59,640,183 bytes), built from the clean tracked source at db8bfb5. The standard APK is `1de6224323741a9f88da35b1aabd2966046b0d05841c15f150694ce4eba14d0e` (57,150,647 bytes). Both Windows products passed exact source compiler/AAR/consumed runtime-class byte comparisons and final DEX instruction checks for both guards. Hermes0.76.9 official AAR remains byte-identical. Both were update-installed and actual base-APK hashes matched; saved/queued work survived offline update, then genuinely ACKed once.

Exact-HEAD Linux CI at3c05b5e independently clean-built both variants and passed their compiled/DEX checks and deterministic JVM red/green seams. The prior db8bfb5 native CI failure is retained: `sdkmanager` was absent from PATH before any native build; the correction uses the installed SDK's explicit executable. Existing mobile/backend/PostgreSQL/container/scanner/hygiene jobs also passed at3c05b5e. [Mobile run](https://github.com/trquoctoann/TravelPartner/actions/runs/50245963505).

## Physical sequence and failure

The fresh owner-designated Redmi23090RA98G/Android16 USB window began with boot101, font1.0 and physical1220×2712/density480. The owner permitted update/observer/disposable data/font/offline/force-stop/reboot/timezone tests and said no app data needed preservation. The tested product nevertheless used update semantics, preserving saved work. Native input/selection observers redact text; they are not human IME proof.

1. First Disruption1→1.45→2→1 completed all3 actual reloads in PID20659, preserving the latest24 edits, middle selection and focus. This includes the exact previously failed2→1 transition. The operator stopped after its bounded Cancel search could not reach the end of the36-item impacts form. It did not recover or restart the renderer; the incomplete60-run protocol remains incomplete.
2. Two separately retained same-PID diagnostic reloads checked settled viewport geometry. Actual fields fit after layout; an immediate selection query on the second change preceded final settling and observed a collapsed range. This observation is retained, not silently labeled a selection pass. Native diagnostics then matched6 runtime attachments/5 acknowledged handoffs/5 lawful hydrations/0 renderer recoveries.
3. A fresh explicitly declared60-change protocol retained that original PID. It began again with Disruption, used1.45→2→1 per case,24 native edits and actual native middle selection per change, required old-editor detachment/replacement, bounded native layout idleness, exact selection/focus and focused-field viewport bounds. Cases1–22 passed, spanning Disruption, checklist, booking, lodging, private place, create trip, trip details and the first ordinary-activity change. Per-family diagnostics matched actual runtime/handoff/hydration increases and0 recovery.
4. At protocol attempt23, ordinary activity1.45→2, the observer saw editor replacement/latest text before the subsequent PID check failed. ADB was still connected; `pidof` returned no product process. At14:36:20.998 local time Android recorded **SIGSEGV / SEGV_MAPERR in FinalizerDaemon**, PID20659. This is a failed continuity attempt. No process restart, fallback, reopened empty form or manual recovery was counted as success. Including the five prelude changes, the fatal event occurred during the28th requested font change of this same product process; this count is not a statistical crash-rate claim.

Raw proof: `.local/b6-sdk-20261218/native-fonts60-settled-073232429490/` contains protocol, all23 attempt rows, redacted observations, interruption diagnosis, owned native tombstone and artifact binding. The prior Disruption/selection/Cancel attempts remain in their own folders. Device preparation/independent post-crash attempts are separately retained. No failed attempt is discarded or replaced by a successful-only sequence.

## Narrow native diagnosis

The product-owned tombstone reports:

```text
FinalizerDaemon, SIGSEGV, fault address 0x0077006500690076
#00 libexpo-modules-core.so: shared_ptr<facebook::jsi::Object>::__on_zero_shared
#01 libexpo-modules-core.so: expo::JavaScriptObject::~JavaScriptObject
#02 libfbjni.so
#04 com.facebook.jni.HybridData$Destructor.destruct
#05 com.facebook.jni.HybridData.resetNative
#10 expo.modules.kotlin.jni.JavaScriptObject.deallocate
#14 expo.modules.kotlin.jni.JavaScriptObject.finalize
```

The crashed Expo ELF Build ID is `ad97b234c22412357c385dbd68cee267d7dcbec0`, matched by `llvm-readelf` against the library extracted from the exact final standalone APK. ELF SHA256 is `0abb6dba2e35e334acd96371a36a4de3cfec4c4ecdaa8d52730edcbd010846d8`. Raw phone-wide crash/bugreport data is not published; collection retained only the debugger dump belonging to this product PID.

This localizes the new failure to Expo's JavaScriptObject/HybridData/JSI object destruction path after repeated runtime replacement. It does **not** establish that the approved monitor or cache guards were absent, nor conclusively identify double free, use after runtime destruction or a data race as the root cause. The source's `JavaScriptObject.finalize()` calls `deallocate()`/`resetNative()`, while the C++ wrapper owns a `shared_ptr<jsi::Object>` and weak runtime holder. The JNI registry uses weak Java references; the outer monitor serializes registry access, not the complete C++ runtime/object lifetime. Those are concrete investigation points, not proof of a third repair.

The approved two guards therefore resolve their deterministic host hazards but are insufficient to establish reliable physical continuity on this artifact. A next bounded investigation must establish ownership/order of wrapper release versus ReactHost/Expo/Hermes teardown, reproduce the failing release path, and present an exact source/version/hash-locked lifetime repair with red/green proof before applying another vendor semantic change. No strong-reference leak, skipped deallocation, forced GC, arbitrary delay, exception suppression, renderer fallback, font cap, version upgrade or persistent draft is used to manufacture success. Further vendor behavior changes require the Architect's explicit decision; routine independent B6 work continues.

## Remaining gates

S05/ADR-009 real continuity is failed; remaining all-family/burst/error/busy/recovery/selection/scroll/lock/purge native coverage is incomplete. Today performance, update/offline/privacy/security/clock and other independent journeys have separate receipts in the [SDK ledger](r1-2-b6-sdk-remediation-evidence.md) and [matrix](r1-2-b6-sdk-remediation-matrix.md). A post-crash normal restart for those independent tests cannot repair this failed sequence or grant B6 acceptance.
