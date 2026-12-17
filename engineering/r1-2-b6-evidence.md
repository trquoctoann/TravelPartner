# R1.2-B6 execution evidence

> **Independent review — 2026-12-17:** CHANGES REQUIRED / B6 BLOCKED at `bd6c70e` (application source `625a56f`), B6-R1/R2/R3 open. [ADR-009](adr/009-process-local-draft-continuity.md) now approves the bounded RAM-only draft-continuity approach; its implementation/physical verification remain pending. See the [review](r1-2-b6-review-2026-12-17.md) and [continuation prompt/checklist](r1-2-b6-remediation-prompt.md). The producer report below remains its original checkpoint, including all failures, timing samples and limits.

2026-12-17, Asia/Bangkok. **PARTIALLY VERIFIED — R1.2-B6 BLOCKED.** Executor evidence only; independent acceptance/deferral decisions stay with the original Architect/Reviewer. R1.2 is not released and R1.3 has not started. Earlier acceptances/closed findings and platform exclusions remain intact. The [assignment](r1-2-b6-implementation-prompt.md), [independent checklist](r1-2-b6-acceptance-checklist.md) and pre-action [matrix](r1-2-b6-execution-matrix.md) remain authoritative; the executor has not marked the independent checklist accepted.

## Blocking findings and remaining execution

**Native live-font changes lose unsaved RAM drafts.** On222d439, a real checklist title present at font1 was empty after Android font1→1.45. The accepted native plugin deliberately reloads Hermes to invalidate RN0.76 Fabric font-measurement caches; RAM-only drafts are recreated. Host dimension/reflow tests do not model that reload. B6 did not remove the accepted workaround or add unencrypted/native draft persistence. A lawful survival approach or replacement workaround requires an Architect-approved contract/implementation decision. The physical live-reflow/draft requirement remains blocked.

**Today target is not fully met.** On final625a56f, warm median1,501.705ms, maximum2,195.096ms: one of10 observations exceeds≤2,000ms. Full cold median3,584.843ms includes startup/security hydration. Observer overhead is included, never deducted to manufacture a pass. All earlier breaches remain. Presentation repairs improved measurements but did not close this gate.

**Native J01–J08 coverage remains partial.** Completed flows below do not establish all required repeated-city/transfer/DayTrip, Red decisions, disruption/transport/protected-record, terminal/Trash, local-failure/busy and cross-account permutations. Those rows are explicitly incomplete. Green host regressions do not substitute for native execution. Resume this matrix after the font dependency is resolved; final-artifact retests and outstanding performance/coverage work remain. No missing device permission/auth credential is inferred: those resources were available. TalkBack was declined and is a separate capability disposition.

## Source, ownership and final artifacts

Entry/assignment `1b0920c853e70dba38e590e987eefce3f5768ade`; B5.4 accepted `c0f3a8d`, source `1aa2270`, B54-F1 closed. Entry index empty; only `.vscode/` untracked. No applicable ancestor/tree AGENTS was found. User `.vscode/settings.json` SHA256 `4c877983b7fe645c5c8bc37cca10c11598f5fe06f9d6e6ce45a1b06261909e3c` is preserved. Vietnamese `docs/`, `.local/`, binaries/captures/DBs/keys remain unpublished. Backend/contracts/schema/workflows are unchanged.

Ordered owned source commits:

- `496b22a0d9e156fe4553f8cf28f5d3f5df0a838f`: fractional authenticated clock samples, two regressions.
- `222d439c97f4b82732152241e7f315c859894ac9`: truthful fixity chips, Android proposal Back, accepted online TZDB entry and hidden Today read guard; four production-route regressions.
- `625a56f8ed4601a3de04c344375fbe0e6a565fa3`: actual device zone, omit hidden Today native trees, human Stack titles; one additional route regression and strengthened hidden-tree assertion.

Final app source **`625a56f8ed4601a3de04c344375fbe0e6a565fa3`**. Evidence/tool publication follows separately; exact publication HEAD/remote/CI is in the handoff response. [Source manifest](r1-2-b6-source-manifest.json) hashes mobile/backend/config/contracts/workflows and test tooling, text CRLF→LF. [Verification manifest](r1-2-b6-verification-manifest.json) preserves commands/UTC/exits/failures/reruns, raw receipt hashes, individual timing samples and soak. An index is not missing physical evidence.

| Final arm64 artifact | Bytes | SHA256 | UTC build / elapsed |
| --- | ---: | --- | --- |
| Standard development | 56,969,307 | `7f5ff1c47886f8e8db9418956b915151976adbc15e33b7c8679c636ab9ed585c` |03:55:37→03:58:29 /171.735s |
| Embedded standalone-offline | 59,437,747 | `a0e3b43edc0e0fd7a4b81453c542f2928e40e134e82755e4d0d51e908c6e6f96` |03:58:29→04:02:20 /231.140s |

Both installed base hashes matched; app data survived updates. Package `com.travelpartner.mobile`, version0.1.0/code1,min24/target34/compile35, Expo52/RN0.76.9 with actual SQLCipher/crypto/boot-clock/security plugins. Official checksum-verified isolated Node22.24.0, pinned pnpm9.15.4/frozen lock, JDK17.0.12/Android35 tools. Portable Node archive SHA256 `4263b6f719b291ceec663d4416100e745429f3981e76eb97d362409e635e3366`. Initial systemNode21.4.0 receipts are historical. No system/dependency/SDK upgrade. Builder removed only its owned ephemeral Android tree and restored package.json.

Earlier496b22a standalone SHA `175bfad228c573b97ecb39a8204fd8eaf9ce6d3b00df2d079980cd77470a8f45`;222d439 standalone `67b80053328c8db99506ff194c1366a098634ce4c0f2e6c0bd347d890c1d52cb`. Their receipts keep those identities. Reboot/queue/font/owner evidence on222d439 is not relabeled final. Affected zone/header/Today/security/protocol behavior was retested on625a56f. Native boot/security/queue architecture was unchanged.

## Fresh verification and failure history

Mobile assignment commands from `apps/mobile`: tsc, API generation check, full Jest, Expo config and Hermes export.

- Final Jest **30 suites/352 tests PASS**,269.03s Jest/270.422s process; accepted345 assertions retained, B53 now66. No weakened act guards/assertions.
- Final tsc PASS in a separate rerun after declaring the unfocused Today return nullable. Initial layout group caught the missing nullable return type(exit2); retained. API drift/config/Hermes PASS; last Hermes export5,659,472 bytes. Full Jest on corrected tree passed.
- Locked backend CPython3.14 standard GIL, uv sync, Ruff lint/format, Linux-target and Windows-target mypy, OpenAPI PASS. Fast pytest rerun **400PASS/75deselected**,68.06s, one existing Starlette warning.
- Fresh real guarded PostgreSQL17/PostGIS3.5 integration **75PASS/400deselected**,322.78s,19 warnings retained. Schema `20261215_0011`, distinct least-privilege `tp_app`/`tp_migrator`/`tp_worker`, RLS/Candidate1 assertions.
- Actual Linux `verify_container_stack.py --no-cache --keep-image`: seven stages PASS195.328s, non-root API/worker/metrics/graceful stop/observability/security. Compose configs PASS. Windows static target is not Linux signal proof. Backend source unchanged from tested assignment tree; exact final CI separately recorded.
- Final operational-document pytest/hygiene/whitespace/publication checks are in the final addendum. Three document tests are not full backend validation.

Retained failures/reruns: first mobile341/345 under simultaneous heavy build work→unchanged345/345183.879s; clock347/347175.416s; Node22347/347199.259s,349/349204.052s,351/351202.282s; final352/352. First backend399pass/1fail caught matrix linking the not-yet-created report→400/400 after creating it. InitialPG68/75 failed old B7 schema guard/contention/timeouts; canonical isolated rerun75/75 without removing guard. Gradle immutable-workspace/build interruptions, ADB install/OEM rejections, wrong config path/Unicode matcher attempts, ENOTEMPTY and act/timing failures remain. Red tests precede bounded fixes; assertion bugs are not mislabeled valid reds. No timeout inflation, warning suppression, assertion deletion or B7 fixture reuse.

## Backend, clock authority and real soak

Docker Linux29.9.3, task PG loopback55436, PostgreSQL17.11/PostGIS3.5.7; dedicated runtime DB `travelpartner_b6_20261217_runtime_test`, guarded integration DB `travel_partner_test`. Actual current API/worker/schema/TZDB/supported commands. Protected booking key configured only in private backend environment. Auth is **supported local simulated GoTrue/ES256 JWKS,TTL300**, actual production JWT/bootstrap/session verification; no live Supabase email/callback proof. No forged identity/server time/ACK.

Worker image `travel-partner-backend:b6-20261217`,digest `sha256:b485b40b4b7b13c42d00c4d7ed1d3fe2f8c5a19bc905f1ac3377e1f444566ab0`; actual private metrics9101→19116. Own docker-run initially inherited API8000 healthcheck: unhealthy while worker9101 returned200. Only the owned setup was replaced with canonical worker probe; healthy/200. No product defect claimed. After a pause an incomplete port listing incorrectly suggested API/auth had stopped; direct sockets and authenticated requests proved original processes/state alive. A safety guard rejected restart before mutation; no session/key reconstruction occurred.

Bounded soak **89 samples,01:14:52.377879Z→01:45:06.671634Z,1814.294s**. Three actual short-future trips PLANNING→ACTIVE→COMPLETED,v2→3→4,six audit transitions once. Lags1.788012/14.456241/0.122016/1.838710/43.899527/1.355088s; larger values coincide with planned outages. Graceful stop01:19:56→01:20:18; actual KILL01:28:02→01:28:47. Five metrics errors retained. Declared-window final jobs: six transitions,31 catchups,one each retention/compaction/TZDB audit succeeded. Production intervals60s catchup/86400s daily unchanged; daily startup occurrences are not a day-elapsed claim. No R1.4/max-load/multi-day/backup-drill certification.

Whole-second trip `5fe7b2d4-2ac2-4fd9-a5d7-8ccb21a299e3`, actual server-derived start03:32:37Z/end03:35:37Z, own Bangkok/Tokyo zones: audit ACTIVE03:32:38.632814Z,COMPLETED03:35:37.398109Z; final phone convergence observed. Initial subsecond itinerary fixture was correctly blocked by strict itinerary parsing; a separate supported whole-second fixture was used, with failed attempt retained and no time contract change.

## Native journeys and recovery observations

Owner-designated Redmi23090RA98G/Android16/API36,arm64,1220×2712/480dpi≈406.67dp,vi-VN/Gboard. Fresh wireless designation checked against USB; every device action targeted confirmed USB explicitly. Initial boot99/no TravelPartner. Owner permitted disposable app data/install/network/force-stop/reboot/time/font and restoration. No stale wireless endpoint used. Serial/endpoints stay local.

**J01–J02,496b22a:** unseeded native sign-in→trip `11d7dc7b-b5fb-4d27-946d-5d44e4aa3f19`→three UI-created ideas(A1M/B2M/C3MVND)→explicit pair replacement A/C→separate anchorB→choose completeA. API/DB confirmed chosen planA, compare opens no version/plan writes. Unicode private place `5e1a44d4-dc4e-4470-bc35-9b4900aaedaf` saved Must-go, not scheduled; exact Day2 picker Cancel returned Day2/no save; one30-minute12:15:17 relative visit ACK/nullUTC. Remaining repeated-city/transfer/return-DayTrip/duplicate and later immutable-budget permutations incomplete.

**Offline/J03/clock,222d439:** real36-item/three-day saved dataset,12/day,three PINNED. Accepted authenticated online preview established current TZDB, then local preview regenerated. Reset stayed in the editor; Android Back returned Today. Genuine airplane1/Wi-Fi0/API/auth mappings removed/no Metro: dependent+15 then+10 delay intents and independent DATE_ONLY task saved pending,zero ACK. All3 survived force-stop/cold reopen and physical reboot99→100 without reinstall/deletion. CachedToday unanchored,Start blocked; reconnect real new anchor→0pending/0review/0failed. Two200/one201 genuine ACKs;17:25:17/duration30/v3,task2026-12-21/v1. Operations `e93dc62b-8834-487d-aee8-6e1b6d09d63a`,`dd291fca-3039-46cb-9e76-8ee4e680dc77`,`e995117b-e13f-4690-a93a-161029f621cc`,unique once. Reboot ADB disconnect/observer launch timeout retained; only observed boot100/boot_completed1/retained queue establishes outcome.

Physical same-boot+30/−30min wall-clock showed skew banner/server-anchor wording, native elapsed uptime increasing. Honolulu changed/restored; final625a56f showed actual Pacific/Honolulu rather than UTC. Actual automatic time/zone restored. Precision≈1s; exact15min versus15min+1ms host proof distinct. Same-boot force-stop observed; no measured deep-doze-duration claim.

**B54/J05/J07,496b22a:** offline settings6→3 one intent, independent DATE_ONLY one intent. Supported host server change caused real409 VERSION_CONFLICT operation `424a0d78-97b9-437a-bef7-4c51caf6dc8b`; independent task ACK/review1. Matching3 blocked Save; Discard→Back retained3,eventually enabled renewal; renewed SaveACK,serverv5/density3. Premature observer waits retained. All barrier/reauth/later-authority combinations on finalAPK not claimed.

**Protected booking,J04,496b22a:** actual booking `15cf4783-d637-4e61-a46d-a31301308170` native60→30/end coherent; backendv2,start2026-12-18T12:00:17Z/end12:30:17Z/duration30. Post-save wait sought a below-fold add button and failed; API200/persisted interval separate proof. Linked lodging `f06df5d1-77dd-4395-8ccf-f572c38ac788` is supported API setup only; later native lodging/cancellation/composite/source-review/disruption/transport/commitment completion not claimed.

**Protocol,J07,final625a56f:** loopback proxy injected canonical410/429/503/426, never ACK/time/snapshot data. First malformed envelope missing instance/request_id became transport failure; pending/backoff retained, tool setup corrected. Canonical410→actual authenticated v3 snapshot200/JCS swap,onepending retained under503 upload hold→real201ACK afterPASS. Retry-After3 on429/503→changes200 after3.246051/3.387457s.426 retained one DATE_ONLY intent and unsaved preference4,blocked Sync/Save. No competing screen retry loop/queue reset. Full dependent pre-image/reapply/local-failure matrix remains incomplete.

**Received revoke/logout,J08,final625a56f:** supported backend revoke-all200,epoch2/revoked_count15. Phone received it on foreground protected navigation→sign-in, account DB files/account KEK/DB/scope/token entries removed. Retained426 intent/draft intentionally erased by this explicit security test, **not ACKed or erased to hide recovery failure**. Reauthentication completed; ordinary native logout again removed account DB/session/account keys. Only generic device-root/index/device-ID entries and TEE wrapping alias remain by contract. Initial wrong assertion expected generic alias0; retained failure corrected by entry-name-only verification, no key values read/exported. Below-fold session history/login-transition observer failures retained. Cross-account/scope/late/busy matrix incomplete.

## Physical security, font and participant scope

Final diagnostics TRUSTED_ENVIRONMENT/hardware true,StrongBox false,SecureStoreTEE,FLAG_SECUREtrue,API36/boot100. Builder inspected backup/extraction/network/native restrictions. Screenshot222d439 concealed product content; unrelated OS overlays not interpreted/published. Final625a56f actual8s screenrecord decoded27frames: protected interior x200..width−100/y290..height−100 black in27/27,excludingOS bars/left overlay. This is bounded capture evidence, not permission to disable secure controls.

SQLCipher DB non-SQLite header; DB/WAL/SHM zero defined note/schedule/reference canaries. Current product logcat40901bytes zero those canaries/JWT-like pattern. API stdout/stderr/ownedworker/audit/idempotency/outbox bounded scans zero defined canaries;70/70 then73/73 uniqueoperations. Legitimate normalized server private fields and ignored fixture/action logs may contain supplied input. No unbounded zero-leak claim; clipboard/URL/intent/full-private-file audit incomplete.

Actual native TextInput rendering pixels at font1/1.45/2:406.67dp **42/64/78px**; constrained360.15dp **48/72/89px**. Native metadata/selection observed, not only adbsettings. Android/OEM nonlinear scaling means requested2 is not blanket2×glyph proof. Unsaved draft loss on reload recorded; supplied text was explicitly re-entered for glyph measurement, not declared retained. No font cap/new palette/redesign. Six input samples do not prove all-family pixels/contrast/states.

Consenting familiar-owner≈5min pilot222d439/360.15dp/font1.45: rapid accented typing/selection/insertion,keyboard reachability,Home/resume draft/focus,Today→Plan→More,Booking or preferences edit/Cancel,noSave,Recents privacy. Owner reports groups1/2 work correctly and group3 conceals content. Actual duration/substep timing/assistance not independently measured. Owner self-report is not novice/spokenTalkBack/hardware keyboard/direct executor pixel proof and does not close live-font-reload loss. TalkBack installed but owner declined; leftdisabled. No participants were recruited or invented. Original StrongBox/iOS/MapLibre/live-cloud/200%-hardware/R1.4 boundaries retained, no GAclaim.

## Timing: declared final protocol and every sample

Representative36 real fixed-local saved items/3days plus booking/lodging; standalone,genuine airplane/Wi-Fi-off,no Metro/API mappings. First enabled visible saved activity action is readiness; awayroute verifies it absent. Android elapsed realtime route-intent→ready includes command/JS/query/render/observer overhead. Cold includes full force-stop/launch/security hydration. Test-only observer09 prunes invisible ancestor trees while preserving refreshed visible/enabled criterion; full dumps retain hiddennodes. Earlier observers/results remain distinct; no overhead subtraction.

Final625a56f warmms: **2195.096,1630.022769,1486.090154,1538.788615,1341.937538,1398.653615,1313.443077,1316.781308,1517.319692,1618.337**. Min1313.443077/median1501.704923/max2195.096,**1/10breach**.

Coldms: **4653.579616,3609.395,3459.999770,3557.996693,3584.843077**. Min3459.999770/median3584.843077/max4653.579616,**5/5above2s**. Startup cost not hidden. Online≤3s protocol incomplete.

Historical496b22a warmmin2360.123154/median3128.902539/max4247.600308(10breaches);cold3834.900308/4239.355770/4536.941231.222d439 eventobserver warm2349.031923/3658.9261155/4227.407770(10breaches),cold3759.248308/3774.614539/5956.284078. Manifest includes every completed-run sample and failed/interrupted receipt hashes. No maximum-load/statistical certification.

## Proposed checklist dispositions, not acceptance

All IDs below use unchanged `B6-` prefix. “Observed” means only the bounded scope above.

| Row | Proposed evidence disposition |
| --- | --- |
| ENTRY-01 | Observed entry, index, authorities, pre-action matrix and preserved user file. |
| ENV-01 | Observed designated phone and isolated runtime; simulated auth qualifier. |
| DATA-01 | Observed supported current-v3/manual setup, verified snapshot and real ACK; old guard retained. |
| REG-01 | Observed 352 mobile/400 backend tests and final type/API/config/Hermes; document checks below. |
| PG-01 | Observed 75 current-schema real PostgreSQL tests; failure history retained. |
| CONTAINER-01 | Observed actual Linux/container checks; setup health error corrected; CI separate. |
| BUILD-01 | Observed both final APK builds. |
| ARTIFACT-01 | Observed final source, hashes and installed base; intermediate identities explicit. |
| AUTH-01 | Observed actual JWT/bootstrap/TTL/session with simulated auth; cloud deferral retained. |
| ROUTE-01 | Partial unseeded three-idea/compare/anchor/chosen chain; later immutable/editor permutations incomplete. |
| PLAN-01 | Partial private/save-only/Day2 Cancel/relative one-save; repeated visits, transfer, DayTrip and duplicates incomplete. |
| EXEC-01 | Partial dependent delay/Reset/Back/durability; all Shorten/Skip/Undo/Red/DONE/Backup permutations incomplete. |
| RECORDS-01 | Partial exact booking interval; lodging setup; disruption/transport/composite/review/cancel incomplete. |
| TASKS-01 | Partial DATE_ONLY/real409/B54 renewal; seven preference/range/default/barrier permutations incomplete. |
| LIFECYCLE-01 | Partial trusted24h/unanchored Start/automatic states; explicit terminal/Trash/boundaries incomplete. |
| WORKER-01 | Observed bounded automatic feed/audit/device/PG races; manual native permutations incomplete. |
| SOAK-01 | Observed 30m14.294s interruption window; no R1.4 claim. |
| OFFLINE-01 | Observed genuine outage, dependent/independent work and ACK in the bounded scenario. |
| DURABLE-01 | Partial force-stop/reboot/encrypted files; physical kill during local transaction and local failure incomplete. |
| REPREVIEW-01 | Partial identified409/discard/renewal; all Keep/reapply/pre-image permutations incomplete. |
| PROTOCOL-01 | Observed canonical injected410/snapshot/pending/ACK,429/503 backoff,426 draft gate; dependent scope limited. |
| CLOCK-SAME-01 | Partial same-boot/force-stop/skew; measured deep-doze window incomplete. |
| CLOCK-BOOT-01 | Observed99→100/unanchored/Start blocked/new anchor/once-only ACK on unchanged native222d439. |
| CLOCK-SKEW-01 | Observed physical±30min/Honolulu/restore; exact threshold host proof separate. |
| TIME-MONEY-01 | Partial seconds/nullUTC/DATE_ONLY/booking; full DST/FX/transport/commitment/baseline scope incomplete. |
| SECURE-01 | Observed TEE/FLAG_SECURE/screenshot/recording/encrypted DB/WAL; StrongBox unavailable. |
| PURGE-01 | Partial received revoke/ordinary logout/account file/key purge; switch/scope/late busy work incomplete. |
| PRIVACY-01 | Partial bounded canary audit; broader clipboard/URL/intent/file scope incomplete. |
| SLA-01 | OPEN: warm1/10 breach, cold5/5 above2s, online protocol incomplete. |
| FONT-01 | BLOCKED: native font reload/draft loss; six glyph samples/owner pilot are not an all-family pixel pass. |
| IME-01 | Partial owner pilot; live-font draft retention BLOCKED; final all-form/error/busy/recovery scope incomplete. |
| A11Y-01 | NOT_RUN: owner declined TalkBack, hardware keyboard unavailable; prior mandatory-scope exclusion retained. |
| USERS-01 | GAP: familiar-owner pilot only, no consented novice participants. |
| RESTORE-01 | Observed initial settings/task resource restoration below; boot increment intentionally irreversible. |
| EVIDENCE-01 | English matrix/report/manifests/summary; core gaps explicit. |
| SIGNOFF-PUB-01 | Readiness BLOCKED; normal focused publication, exact-HEAD CI separate; no self-acceptance/release. |

## Handoff

The [milestone summary](r1-2-execute-solo-evidence.md) carries this blocked checkpoint. Resolve the native font dependency with the Architect, address/measure remaining Today breach and complete outstanding native matrix. Preserve raw receipt/failure/artifact provenance. Final task-owned restoration and publication checks are appended before publication. No held feature, provider action or cloud deployment/R1.3 follows.

## Restoration and final runtime receipt

Initial font1/physical480dpi/no override, timeout60000ms, automatic time1/zone1, Asia/Ho_Chi_Minh, airplane0/Wi-Fi1/mobile-data0, rotation0, accessibility disabled/no services, Gboard, hardware-IME setting and Wireless debugging1 were restored and compared with entry inventory. First restore correctly detected reboot had disabled Wireless debugging; the supported setting was restored without reusing any old endpoint. BOOT_COUNT100 is the intentional reboot result and cannot return to99. Task Probe, temporary captures and task ADB mappings were removed. Final standalone remains installed, explicitly signed out after the documented security purge; no pending intent is falsely called ACKed. System volume/personal apps were not changed.

Task-labeled worker/PG containers, their verified anonymous owned volume and private network were stopped/removed; verified API/auth/proxy processes stopped; task-started ADB daemon stopped. Built backend image remains a local cache artifact. Final isolated DB inspection before removal: schema20261215_0011,74/74 unique operations,11 lifecycle transitions SUCCEEDED/2 CANCELLED/1 future PENDING,339 catchups SUCCEEDED,three daily handlers SUCCEEDED,zero due executable pending jobs. Later counts are extended observation, not relabeled 30-minute soak counts. An initial read-only cleanup query used nonexistent run_at; available_at corrected it before any cleanup mutation. No unrelated resource was stopped.

Final local publication checks: operational handoff pytest **3/3 PASS,0.36s**, repository hygiene PASS and staged whitespace PASS. All **531 source/config/contract/tool hashes** and both final APK hashes matched their manifest. The user editor-file hash remained unchanged; index contains only ten explicitly owned English evidence/test-tool files. `origin/main` was checked at assignment1b0920c before the normal focused push. Exact resulting publication commit, remote equality and exact-HEAD CI outcomes are supplied in the final handoff; entry CI is not substituted for final CI.
