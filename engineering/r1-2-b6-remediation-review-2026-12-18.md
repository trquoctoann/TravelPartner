# R1.2-B6 — Independent review of ADR-009 remediation checkpoint

2026-12-18, Asia/Bangkok. **CHANGES REQUIRED — PARTIALLY VERIFIED; B6 REMAINS BLOCKED.** Approve bounded implementation of the two locked-SDK lifetime guards through the [Architect decision](r1-2-b6-sdk-lifetime-decision-2026-12-18.md). This removes the request-for-approval dependency; it does not close B6-R1, R2 or R3. Earlier B0–B5.4 and DUX acceptances and platform deferrals remain intact.

## Scope and source identities

The owner submitted six latest commits: `33f7465`, `5239c65`, `b53f692`, `9ed6d3f`, `0873a26`, `1a4e14d`. The exact reviewed HEAD is **`1a4e14d55e9e51dfbfe7674f67b0be4443aa88f7`**. Application source is **`5239c65c6a520825d0f6ff2e90fd23b963710695`**; APK build HEAD is **`b53f692d0de3ad9fd83f602991d9d786de0103dc`**. The later evidence/tool commits do not replace those identities.

The preceding ADR-009 implementation chain since Architect commit `18580e7` had no independent acceptance in this chat. Review therefore also inspected its shared JS draft ownership/policies, provider/auth gates, native process holder/bridge/plugin, form integration, Today source readiness and unapplied SDK proposal as dependencies of the latest submission. This is not a claim that unexecuted native branches passed. Entry index was empty; only `.vscode/` was untracked. No applicable AGENTS was found; user settings retain SHA256 `4c877983b7fe645c5c8bc37cca10c11598f5fe06f9d6e6ce45a1b06261909e3c`.

## Current findings and dispositions

| ID | Priority / current decision | Evidence and next requirement |
| --- | --- | --- |
| B6-R1 | **P2 OPEN — implementation approval now granted, native failure unresolved** | The process-RAM capture/hydration integration demonstrates bounded continuity but the all-family physical sequence fails on its 30th reload with a blank renderer and lost Disruption input.29 earlier successes and the later font1 owner pilot do not close it. Approve only the two semantic guards and reproducible native integration in the [SDK decision](r1-2-b6-sdk-lifetime-decision-2026-12-18.md); require final APK and repeated native/security/action proof. |
| B6-R2 | **P2 OPEN — offline and online SLA breach** | Current standalone records offline max **2025.942539ms**,1/10 above 2000ms, median 1641.045423ms; online max **3092.212384ms**,1/5 above 3000ms, median 2601.633847ms. All20 attempts are retained. Full cold median 3531.671154ms/max3604.609770ms is a separately reported startup measure, not a newly passed 2s gate. No rounding or observer-overhead subtraction is accepted. |
| B6-R3 | **P2 OPEN — required native branches incomplete** | Exact residuals remain in the [matrix](r1-2-b6-remediation-matrix.md): day/place/transfer/duplicate/refinalization, records/transport, busy/failure/protected/history, settings/lifecycle/manual-worker, dependent recovery/protocol, exact transaction interruption, deep sleep/final reboot guard, time/money/DST/FX and account/scope/late/busy/privacy/font states. Actual recent delay/reset/Undo/Back/Save evidence is recognized below; full journey closure still requires the remaining branches. |
| B6-PRIVACY-D1 | **Observed HTTP cache retention defect CLOSED within reviewed scope** | Original native audit found8 plaintext response bodies despite encrypted DB/WAL. Source5239c65 disables RN disk cache before network startup, removes only canonical legacy `cache/http-cache`, fails safely on unsafe cleanup, and adds request no-store policy. Independent JVM reproduction plus producer final native update/traffic/audit on both APKs support closure of this specific defect. Broader PRIVACY/PURGE rows remain partial; clipboard and unrun races are not certified. |
| B6-DOC-01 | **P3 CLOSED — current evidence navigation reconciled in review docs** | Matrix EXEC-01 still says final Shorten/Undo/Reset/Back evidence is unrun although the ledger's `native-j03-delay-final-01.log` records those bounded actions and one real ACK. Its final sentence mentions only online latency, omitting the disclosed offline breach. Handoff also contains an earlier device-available statement before its final closed-window notice. The current matrix EXEC row/final sentence and handoff notice are now reconciled by this review; original failed/rerun history and source identities remain. No application change was made. |

No additional blocking code defect was established by this bounded review. Incomplete physical security/action permutations remain acceptance requirements; a green host suite does not replace them.

## Independent checks

| Check | Result / scope |
| --- | --- |
| Fresh full mobile | **36/36 suites, 399/399 tests PASS; 181.080s Jest, 182.196s process** on isolated portable Node 22.24.0 with existing dependencies and required Python/SQLite subprocess access. No assertion/source fix or failed reviewer full run. |
| Fresh TypeScript / API drift / Expo config / Hermes | PASS. Default-public-config Hermes smoke export **5,715,481 bytes**; not an APK rebuild or byte-identity claim for producer public config. |
| Source/tool manifest | **554/554** normalized local file hashes match; no mismatch. |
| Raw receipt index | **2324/2324** indexed ignored receipts exist with matching bytes/SHA256. Integrity does not imply all required scenarios were executed. |
| Standard artifact | **56,985,707 bytes**, SHA256 `a6b49d766eb1b173c332a0df6f4cc997d5908bd65b7236bb2d02c93cba94f74a`; independent local hash matches manifest. Producer update/installed identity/offline pending retention/once-only ACK receipts reviewed. |
| Standalone artifact | **59,475,239 bytes**, SHA256 `cbf9d0ced3d12964979e31f1cf235165a916d7de01e477095d1e0373a21486dd`; independent local hash matches manifest. Producer final timing/privacy/update/installed receipts reviewed. |
| HTTP privacy JVM proof | Independently compiled generated policy + unchanged RN provider with packaged OkHttp 4.9.2/Okio 2.9.0. Original real-loopback response caches plaintext; policy removes legacy cache, prevents new response cache and preserves sibling sentinels; repeat install passes. Minimal Android stubs limit this to JVM transport/filesystem proof. |
| JNI monitor JVM proof | Independently reproduced unchanged locked-source concurrent mutation/exception; ignored diagnostic outer-monitor copy prevents mutation/exception. No installed SDK edit. |
| RN cache ownership JVM proof | Exact setter/deleter/finalizer bodies in independent isolated seam: original old/never-cached view removes replacement; patched identity guard retains replacement, including equal-text objects, and preserves current-owner/unrelated-tag cleanup. Deliberate finalizer calls are not physical GC scheduling proof. |
| Proposed patch applicability | Independently checked/applied only to ignored diagnostic source copies; all 3 installed original dependency hashes remain unchanged. No patched native artifact is claimed. |
| Exact submitted-HEAD CI | GitHub API confirms [Mobile50219647183](https://github.com/trquoctoann/TravelPartner/actions/runs/50219647183), [Backend50219587347](https://github.com/trquoctoann/TravelPartner/actions/runs/50219587347), [Hygiene50219587161](https://github.com/trquoctoann/TravelPartner/actions/runs/50219587161), all completed/success at `1a4e14d55e9e51dfbfe7674f67b0be4443aa88f7`. |
| Backend / PG / container / soak | Backend/contracts/workflows unchanged from the Architect baseline; producer 400-fast/75-PG/container/30m14.294s receipts are reused only for their original scope with source identity. No new reviewer backend runtime, PG suite, native manual-worker race or R1.4 test was performed. |
| Fresh document checks | Operational handoff/link tests **3/3 PASS,0.75s**; repository hygiene and whitespace PASS. Source/tool554 hashes, original3 SDK hashes, user settings and empty index rechecked; HEAD remains `1a4e14d`. |
| Device and owner | Producer final native evidence/restoration reviewed. Owner font1 self-report is familiar-owner evidence only; no new reviewer phone session, participant, cloud callback, effective200% hardware or assistive-technology proof. The device disruption window is closed. |

Reviewer diagnostics/receipts remain ignored under `.local/b6-review-20261218/`; the production dependency bytes, app source and submitted tests were not changed. Three vendor methods were evaluated only in isolated JVM/diagnostic copies. No device action, commit or push occurred in this review. English review/decision/continuation/current-status documents are left unstaged.

## Next engineering batch

Execute the [SDK continuation prompt/checklist](r1-2-b6-sdk-continuation-prompt.md). First establish reproducible patch/source-build/compiled-byte provenance. Then rebuild both production APKs, demonstrate repeated actual font/IME/draft/security behavior, resolve final Today breaches and finish the remaining native core scope. Routine work under the written decision is approved; no SDK version upgrade is granted. A new concrete source-build incompatibility or continued renderer fault needs a narrow failing proof, not a relaxed success criterion.

The original 36-row checklist and C01–C17 continue to govern overall B6 acceptance. Only the previously reviewed CLOCK-BOOT row changes to PARTIAL for the current-artifact offline observation gap; earlier boot99→100 remains valid historical evidence. Source/plugin changes require affected final-artifact retests even where an earlier bounded receipt was reviewed. The new SDK checklist is execution guidance, not self-acceptance authority.

Unchanged deferrals: TalkBack declined/NOT_RUN with its prior mandatory-scope exclusion, hardware keyboard/novice participants unavailable, actual OEM effective200%/StrongBox/iOS/MapLibre/live-cloud gates separately retained. Normal font1 feedback and automated setText do not close max-font/reload/composition or novice-use requirements. B6 remains blocked and R1.2 remains unreleased; R1.3 is not started.

## Documentation commit requested after review

The owner subsequently requested committing the completed English SDK decision, execution prompt/checklist, review and reconciled status documents. That focused documentation commit preserves the reviewed application/dependency/test sources, original evidence/manifests and all unresolved B6 gates. The earlier no-commit/unstaged statement describes the review checkpoint. This publication implements no vendor patch, grants no B6/R1.2 acceptance and performs no device action. No remote push is included in this local commit request.
