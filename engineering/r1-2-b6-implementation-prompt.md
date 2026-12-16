# R1.2-B6 — Production Android, Backend and Operational Validation

2026-12-16, Asia/Bangkok. **PREPARED FOR EXECUTION — CHATGPT SOL 6.1, EXTRA HIGH.** Use the owner's selected model/reasoning setting in the executor chat; this document does not select it. This preparation changes English planning/status documents only. **No B6 build, database/worker run, device action, participant test or milestone acceptance is claimed.**

## 1. Role, accepted baseline and reading order

Act as Lead Validation Engineer and Frontend Implementer for TravelPartner in `D:\Project\TravelPartner`. Execute **R1.2-B6** against the actual production application and isolated test backend, repair bounded demonstrated defects when needed, and deliver reproducible English evidence for independent Architect/Reviewer review. Do not stop at a host suite, APK build, procedure or component proof when the required environment is available. B6 is the verification batch after B5.1–B5.4, not a new feature or visual programme.

Accepted B5.4 is **`c0f3a8def064016e4163c76cc832c1c09d6f1831`**, remediation source/tests **`1aa2270abf5acd781988a2529e613354d33a4b3a`**; **B54-F1 CLOSED, 28/28 bounded criteria PASS**. Independent full Jest passed **30 suites / 345 tests**, including 25 B54 and 61 B53 cases, plus the unchanged reviewer probes 2/2. Type/API/config/Hermes/docs/hygiene and exact-HEAD CI passed. Acceptance/status publication is **`52488ebded48bc3d6cb39ceef5828ea49d958b33`**; this assignment publication follows it. Inspect actual newer commits before relying on the snapshot.

B5.3 `7c4686a`, B5.2 `5f69ff7`, B5.1 `12ed703`, B4 `9415688`, B3 `611f251`, B2 `bbbea016`, B1 `6e5eede`, B0 `05c6435`, R1.1 `93fdc28` and JOB-01 `28be72d` remain accepted within their recorded scopes. B51/B52/B53/B54 and B4 findings remain closed. ADR-007 Candidate 1 is settled; the historical R1.1 checklist P3 already has its closure label. Do not restart Foundation/JOB-01 discovery or reopen the approved interface.

Read in order:

1. This assignment, [B6 independent checklist](r1-2-b6-acceptance-checklist.md), [review register](review-register.md), [B5.4 final independent review](r1-2-b5-4-final-review-2026-12-16.md), [remediation evidence](r1-2-b5-4-remediation-evidence.md) and [milestone plan](r1-2-execute-solo-implementation-plan.md), especially its R1.2 exclusions.
2. [B6 validation handoff](r1-2-b6-validation-handoff.md), [B54 integration matrix](r1-2-b5-4-integration-matrix.md), actual route wrappers and J01–J08 tests. The handoff is a procedure, not an executed receipt.
3. [B4 runtime contract](r1-2-b4-mobile-runtime-contract.md), B3 final review/contracts, [reliability contracts](reliability-contracts.md), [operations guide](operations-guide.md), [failure recovery](runbooks/failure-recovery.md), [monitoring and alerts](runbooks/monitoring-and-alerts.md), actual runtime/store/worker/clock/native plugins and current tests.
4. Existing [Android production runbook](r1-1-b7-runbook.md), [security/auth runbook](r1-0-b6-runbook.md) and [R1.1 acceptance/deferrals](r1-1-explore-and-plan-evidence.md#7-carried-forward-r10--platform-deferrals-unchanged). Reuse methods, not historical APKs/schema IDs/ports/results. `b7_fixtures.py` explicitly targets schema `20261209_0007` and v2: **do not remove that guard or use it against current R1.2 schema**.
5. [DUX-05 handoff](ux/dux-05-implementation-handoff.md), [DUX-02 foundations](ux/dux-02-foundations.md), [DUX-04 corrections](ux/dux-04-interaction-refinements.md)/[acceptance limits](ux/dux-04-acceptance.md) and frozen visual references. Retain Monochrome Journeys revision 3, layout/palette/system font/shared primitives and all existing authorizations/constraints.

Check applicable AGENTS.md in ancestors/affected directories, entry Git status/index, recent history and source/build drift first. At preparation the index is empty and only user `.vscode/` is untracked. Preserve user/editor changes and ignored Vietnamese `docs/`/`.local/`; never publish or copy them wholesale into tracked artifacts. Engineering/product artifacts are English; Unicode user/place text stays verbatim. The original Architect chat retains independent review and acceptance authority.

## 2. Scope, gate classes and deferrals

**Core B6**: fresh locked host/backend/PostgreSQL checks, actual native APK identity/build/install, production J01–J08, offline persistence/recovery, trusted clock/reboot, physical security/purge/privacy, lifecycle/worker operational behavior, bounded soak, measured offline Today and physical layout/form behavior. Demonstrated regressions in accepted behavior must be corrected or remain explicit blockers.

**Capability/UX evidence**: record actual 200%-capable hardware coverage, TalkBack/hardware keyboard and representative first-time-user results when resources are available. Preserve the existing R1.1 hardware/StrongBox/live-cloud/iOS/MapLibre deferrals and its TalkBack mandatory-scope exclusion; those historical acceptances are not reopened. Current R1.2 assistive/participant evidence remains valuable and explicitly separate. Never convert an OEM limit, absent hardware/participants or an unperformed test into PASS. The reviewer decides whether a named carried-forward deferral is compatible with bounded local acceptance; neither executor nor this assignment grants GA, staging/beta or iOS release approval.

No map/SDK/dependency upgrade, redesign/new logo/theme, new domain/protocol/schema/clock/queue/security architecture, cloud provisioning/deployment, real provider purchase/cancellation/refund, global collection, R1.3 Vault/expenses/reminder delivery or R2/R3 work. R1.4 full offline-hardening soak, LOAD-01 maximum-bounds benchmark and coordinated backup/restore drill remain excluded. B6's bounded operational observation below is not a claim to have completed those R1.4 programmes.

Bounded test automation, privacy-safe timing instrumentation and test-only current-v3 fixture/fault tooling are allowed if needed. Keep them outside shipped customer routes and production authority. Prefer existing supported UI/API and current test seams; do not import host scenario loaders into the app, add screen SQL, patch JWT claims, weaken TLS/SQLCipher/Keystore/FLAG_SECURE, invent server time or fake a successful provider action.

## 3. Work sequence and environment ownership

Create `engineering/r1-2-b6-execution-matrix.md` before destructive test actions. Map every checklist row/J01–J08/gate to exact source, artifact, environment, inputs, procedure, expected result and planned receipt. Record initial services/processes/ports, database names/roles, app installation/data ownership and device settings. Use unique ignored output folders, not older receipts as new evidence.

Proceed in coherent stages: (A) inventory/host/backend/test environment; (B) production APK build/identity; (C) native functional/offline/conflict/security/clock/layout/SLA; (D) worker/outage/soak and any available UX follow-up; (E) bounded remediation, final-artifact retest and evidence. Run independent work while awaiting a genuinely external prerequisite. Keep the owner informed; do not block conversation with a long sleep or silently stop at the first missing device.

Use an **isolated named test database**, current migrations and dedicated disposable accounts/non-PII records. Before any bootstrap/reset/cleanup prove the connected database and target paths belong to this batch; never operate against a production or unrelated dev database. Preserve `tp_app`, `tp_migrator`, `tp_worker` role separation, RLS and Candidate 1 narrow functions. Do not put privileged keys into public client config or print DSNs/tokens/credentials in evidence. Use current workflow/bootstrap tooling, not a stale historical schema target.

Device execution requires a currently connected, user-designated device and an available window. Discover live ADB state; request current connection/pairing details only when missing, never reuse historical IP/port/code/serial. Apply `adb -s <confirmed-serial>` to every device action. Do not install over or clear meaningful existing app data without authorization for that concrete data impact; complete build/other checks while waiting. Use a disposable app account, and coordinate the expected force-stop/reboot/network/clock/font test window once so routine steps can continue without repeated permission questions.

Preserve initial font scale, display size/density, automatic time/timezone, network, accessibility and notification settings. Restore them afterwards, including failures/interruption. Do not change system volume or disable security to obtain a capture. Do not operate personal apps/notifications or send real emails/invitations/messages without explicit authorization. Keep/restore task-owned ADB mappings and services; old runbook global cleanup snippets assume exclusive ownership and must not shut down unrelated work. Stop only processes/containers started by this batch unless the owner authorized otherwise.

## 4. Fresh automated and database gates

From `apps/mobile` on the final code/test tree:

```text
node node_modules/typescript/bin/tsc --noEmit
node scripts/generate-api-types.mjs --check
node node_modules/jest/bin/jest.js --watchAll=false --runInBand
node node_modules/expo/bin/cli config --json
node scripts/check-android-bundle.mjs
```

The accepted starting suite is 30 suites / 345 tests, not a fixed future count. Use approved local Python/SQLite subprocess access; preserve actual failed/interrupted/isolated/rerun outcomes and existing act/behavior guards. No arbitrary timeout inflation, sleeps, warning suppression or deleting assertions to turn a check green.

Use [current backend CI](../.github/workflows/backend-ci.yml) as the locked recipe. From `backend`, install with `uv sync --locked`, verify its declared CPython 3.14 standard-GIL runtime, then:

```text
uv run --no-sync ruff check src tests scripts migrations
uv run --no-sync ruff format --check src tests scripts migrations
uv run --no-sync mypy --platform linux src tests scripts
uv run --no-sync mypy --platform win32 src tests scripts
uv run --no-sync pytest -m "not integration" -v
uv run --no-sync python scripts/export_openapi.py --check
```

Run fresh real **PostgreSQL 17/PostGIS 3.5 integration** with the existing guarded `scripts/bootstrap_test_db.py` and `pytest -m integration -v`, using the distinct test application/migrator/worker environment variables from the workflow and verified isolated target. Record current migration head, role identity and actual counts/results. Do not publish credentials. Windows mypy `--platform linux` is not Linux runtime/signal evidence: run the applicable worker/container checks on a real Linux/container runtime or exact-source Linux CI, identifying which commands/jobs were remote.

Validate current Compose configuration, actual non-root API/worker container/startup/shutdown/metrics and workflow security checks. Do not change pinned images or contracts during validation. Exact-source CI may provide fresh Linux/container/scanner receipts where that is the available environment; it cannot substitute for connecting the tested mobile build to its actual authenticated backend, the live local isolated database/worker scenarios or physical evidence. Record reused versus newly executed results explicitly.

From root run operational-handoff pytest, repository hygiene and whitespace checks. No full-backend result is inferred from those three document tests or mobile-invoked Python parity.

## 5. Production native build and artifact identity

Use `com.travelpartner.mobile`, actual Expo Router/AppProviders/native plugins and locked tooling. No Expo Go, old DUX proof APK or webpage is acceptance evidence. Build **both** standard dev and embedded standalone-offline APKs with the existing builder, after recording public config/environment and ABI:

```powershell
node apps/mobile/scripts/build-r1-android-apk.mjs --abi=arm64-v8a --output-dir=.local/r1-2-b6-apk
node apps/mobile/scripts/build-r1-android-apk.mjs --abi=arm64-v8a --standalone-offline --output-dir=.local/r1-2-b6-apk
Get-FileHash .local/r1-2-b6-apk/app-debug.apk -Algorithm SHA256
Get-FileHash .local/r1-2-b6-apk/app-debug-standalone-offline.apk -Algorithm SHA256
```

Use the actual device ABI (supported `--abi=all` when appropriate), not assumed hardware. Preserve existing `apps/mobile/android/` work: the builder refuses it by default. Do not routinely pass its overwrite flag or recursively delete computed paths; use a verified safe temporary/build checkout if isolation is necessary, following workspace/worktree rules.

Record source commit, current code/config/contract hash manifest, package/version, build mode/ABI/toolchain, APK bytes/SHA-256 and build-summary hashes. Verify the **installed base APK** matches the intended host artifact and app identity, not only a successful install message. Standard dev mode may depend on Metro; use the standalone artifact with no Metro/ADB-network dependency for true airplane/force-stop/reboot tests. Preserve/record data continuity when switching artifacts; do not uninstall away the very pending work being tested.

Any production-code/config/contract/native change after a build invalidates that artifact's evidence for affected behavior. Freeze the fix source, rebuild/reinstall, rerun affected native cases and final automated checks, and bind final acceptance receipts to final source/artifact. Reports can describe historical binaries, but old hashes must not be relabeled current. APKs/native build output/raw captures remain ignored.

## 6. Current-v3 backend, authentication and scenarios

Use an accessible isolated backend with current schema/TZDB, actual authenticated scopes and sync/server time. A local supported GoTrue/JWKS parity stub may control disposable auth/TTL, but label it simulated auth; it is not live Supabase email/native callback evidence. Do not forge token claims or transplant tokens from another account. Natural expiry or supported short TTL is lawful. Existing live-cloud callback deferral remains explicit unless a separately authorized real test is available.

Seed through supported UI/current commands or bounded test-only current-v3 backend helpers that fail closed outside the isolated database. Keep normalized records, derived projections, real changes feed and snapshot/JCS checksum consistent. No direct production client DB seeding, fake ACK, v2 fixture reuse or dated host timestamp as current clock authority. Use current authenticated server time for future/elapsed lifecycle fixtures, with exact own-boundary zones/seconds. Fault injection must be scoped, deterministic and recorded; if transport/version faults are supplied by a proxy rather than caused naturally, name that fact and still exercise actual production coordinator/store behavior.

Perform at least one **unseeded mobile UI** trip→three ideas→comparison/adoption→saved place→scheduled day journey. Other complex scenarios may use reproducible authorized backend setup, with actual generated IDs. Keep a small multi-zone/transfer/return-DayTrip dataset for correctness and a declared representative saved dataset for timing; do not call a tiny blank trip realistic or require R1.4 maximum load.

Run the J01–J08 groups from the [handoff](r1-2-b6-validation-handoff.md) on the native product, asserting UI plus redacted authenticated server/queue/history outcomes where feasible:

- J01–J02: chosen versus compared/anchor identity, any two of 3+, immutable baseline, save-only versus scheduled place, exact repeated-city/day/transfer/DayTrip, private/duplicate context, ordinary Cancel versus Back.
- J03–J04: latest saved/pending delay baseline; Shorten/Skip/Undo/Reset/Cancel/hardware Back/one Save; individual Red decisions, fixed/pinned/DONE protection and history/Backup consistency; closure/defer/transport plan-vs-quote/one combined command/service-detach history, protected booking/lodging/tour/source-specific Needs Review.
- J05–J06: independent DATE_ONLY checklist/settings during a plan conflict, seven Yellow preferences/ranges/defaults, explicit lifecycle/boundary/terminal/Trash behavior. Preserve known canonical limits and R1.3 reminder hooks without claiming notification delivery.
- J07–J08: actual queue/dependency recovery, lock/reauth/revoke/logout/switch and late/busy work. Specifically retest **B54-F1** on device: save 3 against 6 → real identified 409 → Discard → Back → renewed 3 creates exactly one new pending intent; ACK/later authoritative change permits renewal; a matching intent still pending behind a barrier blocks repeated presses across return/reauth.

Preserve exact UTC seconds/full interval/DST/TZDB/relative null-UTC, DATE_ONLY strings and canonical money/currency/FX/commitment/baseline contracts. Unknown source/hours/travel/cost never becomes verified or zero. External reservations remain unchanged by local cancellation/status.

## 7. Offline durability, recovery and trusted clock

Use genuine airplane/network-off conditions on the standalone APK and record the observed state, not just a UI offline toggle. Cached Today remains useful when time is unanchored. Queue multiple dependent plan/execution intents plus independent checklist/another-trip work. Verify Save local pending, zero premature ACK, rollback on failed local save, and convergence exactly once after reconnect. Test app background/resume, force-stop/cold reopen and accepted WAL recovery without uninstalling or deleting app data.

Exercise actual 409 VERSION_CONFLICT/REPREVIEW_REQUIRED with changed server basis, preserved intent and renewed decisions; Keep draft is zero-write, identified discard/reapply respects pre-images/sequence/dependents. Verify 410 through a verified current-v3 snapshot swap preserving pending/pre-images and 426 update-required with preserved draft/blocked unsupported writes. Controlled 429/5xx/network failures retain coordinator-owned backoff/Retry-After and no competing loop. Fault receipts and source identities must make these distinctions reviewable.

Clock cases use the **native boot-epoch/elapsed-realtime bridge and current authenticated server anchor**, not device wall time or a replayed ACK:

1. Same-boot background/deep sleep/force-stop/restart preserves lawful elapsed-time basis and never rolls effective state backward.
2. Physical reboot records BOOT_COUNT increment and a new epoch; offline cross-epoch monotonic subtraction is forbidden. The accepted fallback/unanchored reason is truthful and time-sensitive Start is blocked where required. Reconnect obtains a real new authenticated anchor; verify corrected effective state and no duplicate transition/queue write.
3. Controlled forward/back wall-clock and timezone changes do not become lifecycle authority or alter saved instants. Record actual sample/skew warning behavior; the accepted strict threshold is **greater than 15 minutes**, not exactly 15 minutes. Exact threshold arithmetic can retain fresh host proof; physical observation must disclose its measurement precision.

Coordinate reboot and clock/network changes with the designated device window, restore original settings, and reacquire live wireless details if needed. Do not manufacture receipt timestamps, boot counts, events or server time to avoid waiting.

## 8. Lifecycle/worker operational verification and bounded soak

Run the actual accepted API plus Candidate 1 `tp_worker` runtime against the isolated current database. Read-only list/Today/conflict opens must not mutate lifecycle. With real short future boundaries observe automatic PLANNING→ACTIVE→COMPLETED, sync-feed/audit emission and device convergence, including while app is background/offline then reconnects. Test explicit Start's trusted 24-hour gate, actual-start protection, consequential end change/booking/parking, Complete/Cancel and exact terminal Archive/Restore/Trash semantics.

Exercise worker restart/graceful drain and a bounded interruption/crash/reclaim on task-owned worker processes, manual/worker races, stale generation/cancelled work, duplicate/retry idempotency and due backlog catch-up. Keep the accepted five-handler/four-recurring-schedule boundary, operator authorization/fencing and deferred R1.3 outbox holds. Held reminders must not be fake successes or unexplained DLQ noise. Capture poll health, due/lease/retry/DLQ and lifecycle lag with redacted records/metrics; exact production schedule values and alert thresholds come from current config/contracts/runbooks, not invented SLA.

**B6 protocol choice: observe at least 30 minutes of wall-clock operational soak** on the declared isolated workload, including transitions, interruption/restart and post-recovery stability. Record start/end, poll/schedule configuration, sampled metrics, due transitions and anomalies. This is a bounded validation window, not a new product SLO or R1.4 full-soak certification. Long-period schedules may use supported explicit test configuration or dedicated fresh PG scenarios; report acceleration/configuration and do not claim their production interval elapsed. Do not change production schedules, run destructive retention against unrelated data or claim multi-day outage coverage solely from a 30-minute wait. Label deterministic backlog fixtures versus real elapsed observation separately.

Do other useful verification during the observation window; avoid blocking waits over 60 seconds. Unresolved duplicate transitions, lost work, stuck executable backlog or security/authority violations are blockers, not accepted as noise because an isolated test passed.

## 9. Physical security, privacy, layout and performance

Verify current native FLAG_SECURE screenshot/recents/recording behavior, manifest backup/extraction/network restrictions, SQLCipher data/WAL handling and actual Keystore security level using non-PII canaries. StrongBox hardware attestation remains a hardware-dependent follow-up; do not claim software/TEE is StrongBox. Test temporary lock during read/save, offline auth expiry and genuine reconnect session status, received remote revoke, logout/account switch and account/scope key/cache/draft purge. Offline absence of a not-yet-received revocation is not proof of instant remote wipe.

Audit relevant app/private-file/logcat/API/worker/audit/idempotency/intent/clipboard surfaces for defined canaries, documenting search scope and allowed retained redacted data rather than asserting an unbounded “zero leaks.” Do not copy keys/plaintext DBs/tokens into reports or disable FLAG_SECURE to collect screenshots. Use lawful non-sensitive native measurements/manual observations and disclose where secure-window capture is intentionally blocked.

Inspect actual normal-screen and large-text production pixels/semantics at **360/407dp-equivalent widths and font 1/1.45/2 where the device supports them**, recording physical versus constrained/emulated viewports. Cover all B5 families, terminal/error/busy/conflict states, long Unicode/money/labels/lists, >=48dp hit bounds, contrast roles, safe areas/keyboard reachability, caret/selection/composition, rapid typing, background/live reflow and return focus/scroll. No font cap/clipping/split navigation words, duplicate bar, lost input or hidden actionable control. An adb setting alone does not prove effective raster scaling. If actual hardware caps below 2, record actual maximum and the existing named GA hardware deferral; neither host 200% nor an old DUX proof certifies this production APK.

**Timing protocol**: declare the dataset/source/clock/bootstrap/network state and readiness event before measurement. Capture at least **10 warm route-open samples and 5 force-stop/cold-open samples** of actual offline Today on the standalone APK without Metro; record individual values, measurement method/precision, min/median/max and every breach. Report route-input→correct interactive Today against the existing **≤2-second offline Today target**, and separately report full cold-launch→interactive Today (including startup/security hydration) so launch cost is not hidden. Do not time only the SQL call or drop failed/slow samples; retain auth/lock/bootstrap cases as separately labeled scenarios. Check online behavior against applicable existing ≤3-second targets where in scope. These sample counts are the B6 protocol, not statistical proof of R1.4 max-load performance.

## 10. Assistive and participant follow-up without invented outcomes

When available, run current-device TalkBack names/reading order/error/busy announcements and hardware keyboard traversal/Enter/focus restoration on representative J01–J08 tasks. Record enabled settings, device, observer and actual outcomes. Source props/automated accessibility trees are not speech/focus/usability evidence. Missing capability is NOT_RUN/BLOCKED or the identified existing scope deferral, never PASS; preserve R1.1's owner-approved TalkBack mandatory-scope boundary.

Offer the owner a bounded pilot only when ready, and distinguish that owner familiarity from novice evidence. If representative first-time users are available with consent, use non-leading task wording, record prior familiarity/assistance, first-attempt outcomes/critical errors/time and correction retests separately. Do not invent participants, recruit/contact others without instruction or claim broad usability from the owner. Missing participants remains an explicit UX evidence gap for reviewer disposition rather than blocking unrelated technical verification indefinitely.

## 11. Demonstrated defects, final artifacts and stopping conditions

Record each new defect with trigger, exact source/APK/backend/device, expected/actual evidence and severity before changing code. Bounded implementation fixes for demonstrated R1.2 behavior/native compatibility/test-tooling defects are authorized within existing contracts; use separate coherent commits and meaningful regressions. Do not silently fix during an independent review role, redesign, weaken contracts/guards or alter tests merely to make the result pass. A real new architecture/schema/SDK/security-authority requirement is a named dependency for the Architect, not permission to implement it in B6.

After a fix rebuild the affected production artifacts and rerun applicable device cases plus the final automated suite on the actual final tree. Preserve all failed/aborted/interrupted/isolated/rerun receipts. Repeat or broaden checks only for changes/failures/unresolved concerns. Restore task resources/device settings and verify restoration or explicitly hand off what could not be restored.

If a required device/backend/credential/environment/permission is absent, request the **specific** missing prerequisite and continue independent work. Record affected core rows BLOCKED/NOT_RUN; elapsed time is not consent. A checklist/procedure/CI/host pass is not a substitute. Finish a blocked checkpoint honestly if work cannot proceed, with completed evidence and remaining next action. Never present unexecuted core rows as release-ready.

## 12. Deliverables, publication and independent decision

Deliver `engineering/r1-2-b6-execution-matrix.md`, `engineering/r1-2-b6-evidence.md` and the milestone summary `engineering/r1-2-execute-solo-evidence.md`. Include exact base/ordered own commits/final source/HEAD, current source/artifact manifests and APK hashes, backend/schema/role/device/toolchain/config provenance, actual commands/cwd/results/counts, row/J01–J08 observations, native captures or redacted measurements, worker/soak/SLA samples, defect/fix/retest history and cleanup. Distinguish local/remote, physical/emulator/host, real/simulated auth/fault/time, reused/fresh and observed/unexecuted evidence. Publish only focused English artifacts; keep raw logs, captures, APKs, DBs, secrets and Vietnamese working material ignored. All tracked links must work in a clean checkout.

Keep the independent checklist/status dispositions with the Architect/Reviewer. Supply a proposed evidence disposition per row separately; only the reviewer grants acceptance, waivers/deferrals or R1.2 sign-off. Preserve historical assignments/reviews/manifests. No new upstream feature or cloud deployment follows automatically from validation.

The owner's standing instruction authorizes focused verified commits and normal push to existing `origin/main`. Use existing repo-local identity, English Conventional Commits (subject <=72 characters), explicit owned staging/inspected cached diffs, truthful check/commit timestamps and exact remote verification. Preserve user `.vscode/` and unrelated changes; no blanket add, force-add of ignored artifacts, history rewrite/force-push or fabricated CI/metadata. Verify any CI claim on the exact final HEAD; a green evidence-only commit is not physical acceptance by itself.

Finish **READY FOR INDEPENDENT REVIEW — R1.2-B6** only with concrete executed core results and explicitly listed capability/UX deferrals for reviewer decision. If core execution is blocked, finish **PARTIALLY VERIFIED — R1.2-B6 BLOCKED**, identifying what is proven, which rows lack execution and the concrete prerequisite. Report exact source/HEAD/own commits/push/tests/artifacts/evidence/limitations. **Do not self-accept B6, declare R1.2 released, execute R1.3 or erase an existing deferral.**
