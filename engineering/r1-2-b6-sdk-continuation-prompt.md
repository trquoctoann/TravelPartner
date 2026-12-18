# R1.2-B6 — Locked-SDK guards and final native validation continuation

2026-12-18, Asia/Bangkok. **READY FOR BOUNDED IMPLEMENTATION. B6 BLOCKED / NOT ACCEPTED.** Continue with the owner's selected ChatGPT Sol 6.1 Extra High setting in `D:\Project\TravelPartner` as Lead Mobile Implementer and Validation Engineer.

## Read and preserve current authority

Read the [Dec18 independent review](r1-2-b6-remediation-review-2026-12-18.md), [approved SDK decision](r1-2-b6-sdk-lifetime-decision-2026-12-18.md), [ADR-009](adr/009-process-local-draft-continuity.md), original [continuation assignment/C01–C17](r1-2-b6-remediation-prompt.md), [36-row B6 checklist](r1-2-b6-acceptance-checklist.md), [remediation evidence](r1-2-b6-remediation-evidence.md), [residual matrix](r1-2-b6-remediation-matrix.md), proposal and current contracts before editing. Inspect actual AGENTS, Git/index/newer history and preserve all prior commits/user work.

Reviewed HEAD is `1a4e14d55e9e51dfbfe7674f67b0be4443aa88f7`; application source `5239c65c6a520825d0f6ff2e90fd23b963710695`; previous build HEAD `b53f692d0de3ad9fd83f602991d9d786de0103dc`. Later Architect documents are authority, not new app source. No prior B6 or ADR-009 implementation acceptance is inferred.

## 1. Implement the approved vendor guards reproducibly

The Architect now approves exactly the Expo 2.2.3 outer-JNI-monitor fix and RN 0.76.9 atomic exact-object text-cache deletion described in the decision. This removes the earlier approval dependency; it does not authorize a version upgrade or other SDK behavior changes.

Create readable version/hash-pinned package patches with frozen-install reproducibility and fail-fast unexpected-byte checks. Preserve equal-text distinct-object semantics, uncached/null owner, current-owner cleanup, unrelated tags and the one-argument API. Keep deterministic original-fails/patched-passes JVM regressions; convert necessary diagnostic seams into maintained test tooling without modifying their old receipts.

Use source-built React Android 0.76.9 through a reproducible Gradle substitution after clean prebuild, plus the patched Expo source build. Keep the locked compatible Hermes revision/artifact and all other versions. Required package patch metadata/lockfile/native builder/plugin/CI plumbing is within this approval. Verify actual consumed compiled classes and final DEX implement both guards. Installed npm Java edits, a green host test or a class-name string in an unpatched prebuilt AAR is not enough. Do not shadow SDK classes, rewrite DEX or tamper with shared build caches. Follow the decision's provenance/toolchain conditions; no arbitrary prebuilt binary or unpinned download.

Do not spend an open-ended series of device windows chasing an unverified build. Establish dependency/task/bytecode provenance first, then build both standard and standalone product APKs and declare source/config/native outputs/APK bytes/hashes.

## 2. Prove native continuity, then complete the remaining core scope

Obtain a fresh owner-designated Android test window using current discovery. The prior window is closed; do not reuse old IPs/ports/PIDs or assume restored resources are running. Build/host/backend preparation can proceed while awaiting the window. Preserve meaningful installed data unless the owner authorizes concrete data impact; use supported update installation and test-only isolated fixtures/resources.

Repeat the failing Disruption font2→1 transition and run at least 60 consecutive real same-process reloads across all promised forms with declared 1/1.45/maximum/1 and bounded burst sequences. Retain every failure and verify actual old-editor detachment/new runtime, latest native-delivered edits, selection/focus/context/scroll, effective glyph/layout and zero accidental Save. Manual recovery, process restart or reopening an empty form cannot become a pass. Accessibility edits remain separate from real IME composition.

Test temporary lawful lock/unlock, Save/Cancel/Back/busy commits, exact submitted-generation clearing, stale callbacks, account switch, received revocation/scope invalidation and filled-checkpoint races. Preserve RAM-only/process-lifetime storage, no credentials/keys/preview authority, fail-closed hydration, FLAG_SECURE and all ADR-009 invariants. Test exceptional renderer recovery separately; success through the ordinary path does not certify it.

Close the original matrix's remaining core cases: exact day/place/transfer/duplicate/category/return contexts; execution/records/lodging/transport protection and history; settings/lifecycle/manual-worker; dependent recovery/410/426/retries; exact local-save failure/interruption boundaries; deep sleep/current-artifact reboot offline unanchored Start guard before reconnect; native time/money/DST/FX; account/scope/busy/late/privacy/font/IME states. Recognize the existing final-delay Shorten/Skip/Undo/Reset/Cancel/Back/one-ACK subset as bounded prior evidence, not wholly unrun or whole-journey complete. Use exact source/reuse reasons for unaffected backend/PG/container/soak receipts.

## 3. Close final latency and retain cache privacy

Both current targets remain open: final source `5239c65` offline max2025.942539ms(1/10 breach) and online max3092.212384ms(1/5 breach). Diagnose/repair bounded causes and rerun the final artifact against the unchanged declared current/visible/enabled readiness and representative 36-item/three-day shape. Retain≥10 warm offline,≥5 full-cold and≥5 warm online attempts, including every timeout/slow sample. Offline route target≤2s and applicable online target≤3s remain; full cold startup is separately disclosed. Do not round away a breach, subtract observer costs, drop the first trial, change readiness or weaken security to pass.

Preserve the independently reviewed HTTP cache repair: no native disk response cache before React startup, safe legacy-only removal, API/auth no-store and encrypted saved/queue authority. After final native rebuilds, repeat affected update/offline pending-work/once-only ACK and privacy/security checks. Do not treat the prior8-body failure as erased history or claim all privacy surfaces passed; use a task-owned clipboard canary only with explicit current owner authorization for clipboard impact.

Keep the frozen Monochrome Journeys revision3 layout/palette, current domain/offline/security/time/money/HardBooking contracts, list-first map direction and earlier platform deferrals. No redesign, Foundation/JOB-01 discovery, SDK version upgrade, real provider operation, cloud deployment or R1.3 work. Declined TalkBack and unavailable keyboard/novice participants stay explicit; avoid repeated requests or invented results.

## Execution checklist

All rows start **PENDING** and supplement the original 36 rows and C01–C17; the executor supplies receipts, not acceptance.

| ID | Required outcome | State |
| --- | --- | --- |
| S01 | Actual entry/newer history, approved scope and exact initial dependency hashes recorded; user/ignored/old receipts preserved. | PENDING |
| S02 | Both semantic guards maintained as version/hash-locked patches; frozen install/source hash and deterministic red/green regressions pass without version drift. | PENDING |
| S03 | Clean-prebuild/CI native source substitution and compatible pinned Hermes/toolchain proven; consumed compiled bytecode and both final DEX outputs contain the intended guards. | PENDING |
| S04 | Both final production APKs built, update-installed and hash-matched with source/config/native dependency provenance; no old artifact substituted. | PENDING |
| S05 | Exact Disruption failure and≥60 declared consecutive actual same-process reloads across promised families preserve latest input/context/focus/selection/scroll; no blank surface, lost draft or concealed recovery. | PENDING |
| S06 | Busy/failed Save, Cancel/Back, lock/unlock, stale-generation/switch/revoke/scope and filled-checkpoint native cases pass with no extra intent or protected-data resurrection. | PENDING |
| S07 | Final offline and online route targets pass the declared complete sample protocol; full-cold cost separately retained. | PENDING |
| S08 | Remaining J01–J08, clock/reboot/deep-sleep/durability/time-money/worker core branches have actual receipts; unaffected reuse is justified, not relabeled fresh. | PENDING |
| S09 | Final HTTP-cache/privacy/update/offline/queue/security/native bootstrap and affected saved-work durability proof pass; wider privacy/capability limits explicit. | PENDING |
| S10 | Fresh final full Jest/type/API/config/Hermes plus proportionate native/build/backend/docs/hygiene checks pass; all failures/reruns retained. | PENDING |
| S11 | All 36 original rows/C01–C17 reconciled to current receipts and honest residuals; declined/unavailable platform/participant evidence separate; no core waiver/self-sign-off. | PENDING |
| S12 | Current-window phone settings/resources restored; focused English evidence/matrix/manifests and authorized normal publication/exact-HEAD CI supplied for independent review. | PENDING |

## Delivery

Use fresh ignored receipt folders. Add a separately identified SDK-remediation evidence report and manifests; preserve the original Dec17/Dec18 producer reports, source/APK identities, all failures and old hashes. Update current checkpoint/navigation without rewriting old observations. Preserve the current B6-DOC-01 reconciliation when updating residuals. All implementation, tests, comments and tracked engineering artifacts are English. Preserve `.vscode/`; never publish `docs/`, `.local/`, binaries or secrets.

Proceed through authorized implementation and all available validation. Do not stop at a proposal, one successful reload or a host-only proof. Routine work within the decision needs no additional Architect confirmation. If the narrow build/guards still fail, return exact failed provenance/receipt and a concrete revised diagnosis while completing unaffected work; no unapproved upgrade, persistent drafts, silent exception suppression or relaxed acceptance.

Publish only inspected owned changes under the existing Git authorization; never force-push or rewrite history. Return **READY FOR INDEPENDENT REVIEW** only when mandatory core evidence is complete, otherwise **PARTIALLY VERIFIED — B6 BLOCKED** with exact remaining failures/dependencies. Do not self-accept B6, release R1.2 or start R1.3.
