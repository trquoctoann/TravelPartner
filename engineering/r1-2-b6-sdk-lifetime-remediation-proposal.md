# B6 — proposed locked-SDK lifetime guards

> **Architect decision — 2026-12-18:** [Approved for bounded implementation/validation](r1-2-b6-sdk-lifetime-decision-2026-12-18.md): exactly the two semantic lifetime guards, locked versions and reproducible source-build/compiled-byte verification. This supersedes the approval-pending status of the historical proposal below. No patch was applied by the reviewer and no physical closure/B6 acceptance is granted. Follow the [current continuation](r1-2-b6-sdk-continuation-prompt.md).

2026-12-18. **PROPOSAL ONLY — NOT APPROVED OR APPLIED.** This is a concrete dependency decision for the original Architect, not B6 acceptance. Package/lock files and installed production dependency sources remain unchanged.

## Evidence and current blocker

Source13accce standalone SHA256 `96d6d4ab40002949166bf9c5856c5a733292f199092267689bb9bdd016d8349f` passed29 consecutive actual same-process font reloads in the current all-family matrix. Those include checklist, booking, lodging, private place, create/detail trip, ordinary activity, settings and delay, plus two Disruption changes. Native text-size information, latest24 delivered edits, caret, focus and automatic editor restoration were observed. The30th change, Disruption font2→1, detached the old input but left a blank surface. PID2839 remained. The failed receipt and native error signatures are retained under the current ignored batch; this is not a successful final-family result.

The native log reports `NullPointerException` reading `CharSequence.length()` from a HostFunction during Fabric root completion, followed by ReactHost destruction. It does **not** report the earlier Expo JNI concurrent-modification failure at this point. JSI preserves the JS call stack but not the originating Java text-method frame; attribution of this exact physical exception to the following cache hazard is therefore bounded, not claimed conclusively proven.

Public Android task/Activity recreation later recovered the product in the **same PID2839**, without clearing product data. The latest failed Disruption input72 was **not retained**; the saved queue still contained0 pending/review/failed. This is a manual recovery after a demonstrated continuity failure, not proof that the implemented fallback passed. The first recovery command used an unsupported named CLI flag and is retained separately from the successful numeric-flags attempt.

The actual locked RN0.76.9 source has a demonstrable cross-runtime hazard: `ReactEditText.finalize()` unconditionally removes the process-static cached spannable by integer view tag. A collected old view can therefore remove the replacement runtime's value when that tag is reused. `TextLayoutManager` then returns null for that cache ID. This is independent of the application draft value or server authority.

An isolated JDK17 seam compiles the **unchanged actual cache setter/deleter/finalizer bodies**, explicitly invokes the old finalizer after a replacement view caches a different object under the same tag, and attempts a text measurement. Locked source: replacement entry removed, `NullPointerException`. Diagnostic identity-guard copy: replacement entry retained, no exception; current-owner cleanup and unrelated tags still work. Equal text in distinct objects is included so value equality cannot substitute for ownership. This is host source evidence, not a full Android/RN execution or proof of actual GC timing. Failed compile/operator attempts remain separate receipts.

The previously [documented Expo2.2.3 JNI registry race](r1-2-b6-native-reload-investigation.md) also remains in the locked dependency. Its actual-source JVM reproduction demonstrates different monitors for collector mutation and teardown iteration. A successful ordinary reload or public Activity fallback does not prove those SDK races fixed. The current fallback watches a reload task and is not a reliable general recovery for a new renderer that later faults; its29 successes must not mask the30th failure or guarantee an already-consumed handoff survives.

## Reviewable bounded change

The [proposed patch](patches/r1-2-b6-proposed-sdk-lifetime-guards.patch) changes only:

1. RN text cache: retain the current view's last cached spannable reference and atomically remove the cache entry only when it is still that exact object. Preserve existing current-owner cleanup and the existing one-argument API.
2. Expo JNI collector: lock the enclosing `JNIDeallocator`, matching its existing add/teardown/inspection monitor.

The review artifact uses a zero-context unified diff (`git apply --unidiff-zero`) to avoid whitespace-only context lines in the tracked patch. It was checked and applied only to a separate ignored diagnostic source copy; the original installed dependency hashes remained unchanged. This is patch applicability evidence, not an approved native artifact or production application.

No version bump, new dependency, server/schema/protocol/domain/clock/queue change, persistent draft, secret serialization, automatic submission, UI redesign or weakened secure-window behavior is proposed. This nevertheless changes vendor SDK behavior beyond the approved RAM holder; it is explicitly submitted for an Architect decision. It is not silently treated as already authorized by ADR-009.

Unmodified installed-source SHA256:

| File | SHA256 |
| --- | --- |
| RN TextLayoutManager.java | `d72260e56cc8f1334e0e3f4eac31dd42e8aeb172100bc84512eee11d13f03338` |
| RN ReactEditText.java | `086de31108f7bb8caffa44b152b97db9d4581c5877b92c10a82d14a21de73cf3` |
| Expo JNIDeallocator.kt | `db55b2fc44170b07ef5147a1c54df0596b488cfe250e1ba1ab3cd0c42cb44a67` |

Approval must also settle reproducible native build integration: React Android normally uses a prebuilt AAR, so editing its npm Java source alone does **not** prove the APK contains a repair. Use a reviewed, version/hash-locked source build or approved patched native artifact, verify the actual compiled classes/APK provenance and fail closed on unexpected dependency bytes. The current patch is a review artifact, not a misleading claim that such an AAR has been produced.

## Required proof after any approval

Retain all original failures. Establish deterministic cache-ownership and JNI monitor regressions, then build both actual product APKs from the approved implementation. Repeat the previously failing Disruption case, longer repeated/burst font changes, all promised form families, temporary lock/purge/switch/scope races, exact Save/Cancel/busy generation handling, final security/bootstrap/offline/durability checks and final Today protocol. Verify final source/APK/installed identities and exact-HEAD CI. A diagnostic corrected copy or green host suite alone closes none of these native gates.

[ADR-009](adr/009-process-local-draft-continuity.md) states: “If an acknowledged same-process checkpoint cannot be made reliable within the locked native architecture, return a narrow failing proof and a concrete alternative for Architect review.” The implementation has progressed beyond the narrow checklist proof into29 all-family native successes and a retained failure; further SDK behavior changes need this explicit decision. Unaffected Today implementation, host/build preparation and other B6 procedures may continue while the decision is pending. B6-R1 remains BLOCKED.
