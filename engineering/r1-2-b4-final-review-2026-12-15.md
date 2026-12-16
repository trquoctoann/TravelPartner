# R1.2-B4 — Final Independent Review and Local Acceptance

2026-12-15, Asia/Bangkok. Reviewed exactly three commits after `357131984d4f8bfe90ab606f88cf24232ea877c6`:

| Commit | Scope |
| --- | --- |
| `2685eb71248204f774b6f30952e8ea1b97b92bb7` | Post-final-await session/disposal guards and loader/provider integration; final production source |
| `1f44442924d05d00594827df06cfd502c5d85a1e` | Focused B4-F8 regression split; final test source |
| `941568808b18fafedc2821b38189eaa93aeaadbc` | Remediation evidence and CI provenance; reviewed HEAD |

**ACCEPTED LOCALLY — R1.2-B4 at `941568808b18fafedc2821b38189eaa93aeaadbc`. B4-F1–F8 are closed for their reviewed defects. No new blocking finding was identified. All 28 independent checklist rows pass within the evidence and platform boundaries recorded below. The B4 predecessor gate for B5 is satisfied.**

This acceptance supersedes the changes-requested disposition in the [third re-review](r1-2-b4-rereview-3-2026-12-15.md), [second re-review](r1-2-b4-rereview-2-2026-12-15.md), [first re-review](r1-2-b4-rereview-2026-12-15.md) and [initial review](r1-2-b4-review-2026-12-15.md). Those reports remain historical records; their original observations are not rewritten as successful runs. The [assignment](r1-2-b4-implementation-prompt.md), [checklist](r1-2-b4-acceptance-checklist.md), [runtime contract](r1-2-b4-mobile-runtime-contract.md), [implementation evidence](r1-2-b4-evidence.md) and accepted domain/security contracts govern the scope.

No applicable AGENTS.md was found. Entry reviewer/checklist/evidence/milestone edits, `.vscode/`, UX and ignored local working documents were preserved. The reviewer changed only English review/tracker documents and ignored synthetic verification artifacts. No application or committed test source was fixed; no staging, commit or push was performed.

## B4-F8 closure

The [clock/runtime implementation](../apps/mobile/src/platform/time/trustedClock.ts) now separates awaited reads from pure authority checks. Both `loadConsistentTripTodayProjection` and `loadConsistentTripEffectiveState` recheck session attachment and clock disposal after awaited trip/scope reads and immediately before returning protected results, with no further awaited work after the final guard. Teardown-related database errors cannot be converted into READY. Direct service evaluation/Today returns also check disposal after the scope lookup and before returning.

The [production providers](../apps/mobile/src/bootstrap/providers.tsx) use the shared loaders and bind their callbacks to attachment sequence, active storage identity, clock-service identity and disposal. The public clock-read provider returns no evaluation from a detached/disposed runtime. Source-basis comparison, bounded reload/churn behavior and the lawful offline clock rules remain intact.

The exact independent counterexample from the preceding review was rerun against the new source:

1. Import an authenticated HTTP/ASGI-generated v3 snapshot into real on-disk SQLite.
2. Allow production Today projection and final trip lookup to finish, then hold the last scope-read continuation after SQLite has returned `true`.
3. Set the attachment callback false, call actual `clock.dispose()` and close the actual fixture database; resume the continuation.
4. The loader now rejects with **`ScopeAccessRevokedError: Runtime session detached or locked after final Today scope verification.`** There is **no READY result, cached title or protected model** in the receipt.

Submitted focused regressions additionally cover attachment-only changes with an open database, final-trip-read teardown, database-close ordering, the effective-state loader, direct service returns and unchanged-session controls. Their split in `1f44442` preserves these assertions while reducing the work in each individual test; it does not suppress warnings or weaken the behavior being verified.

## Finding closure ledger

| Finding | Final disposition and evidence |
| --- | --- |
| B4-F1 | **CLOSED.** Current engine authority remains separate from historical confirmation tags. Fresh current-context HTTP/SQLite Ripple Apply is **200** with equal hashes. Historical/mixed-tag regressions pass; the prior independent historical-tag HTTP **200** receipt remains applicable because the context/store adapters are unchanged |
| B4-F2 | **CLOSED.** Temporal create/update/shift projection remains consistent; fresh observation retains correct UTC for the 14:00 Tokyo edit and dated Ripple. Full temporal and Today-order regressions pass |
| B4-F3 | **CLOSED.** Linked hard-booking schedule and budget effects remain present in fresh observations and passing regressions. Previous exact booking HTTP **201** control is reused against unchanged adapters/backend |
| B4-F4 | **CLOSED.** Fresh simultaneous note/title edits preserve both fields and lawful deferred base binding; transactional source-change/ACK regressions pass |
| B4-F5 | **CLOSED.** Fresh COMPLETED timing edit is rejected without queued work; submitted lifecycle/action matrix passes |
| B4-F6 | **CLOSED.** Fresh production revoke/purge still throws and recreates zero progression rows; dispose/account and other-trip controls pass |
| B4-F7 | **CLOSED.** The independent post-evaluation cancellation reproduction still returns CANCELLED/version 3 with the matching material source basis; completion, postponement/timezone, offline progression and bounded-churn regressions pass |
| B4-F8 | **CLOSED.** Exact final-scope-read detach/dispose/actual-DB-close reproduction now throws and returns no protected data; both focused new loader/service regression tests pass |

No additional P1/P2 or B4-specific follow-up is recorded. The separate historical nonblocking R1.1 P3 and documented platform deferrals are retained.

## Fresh independent checks

Commands are relative to repository root except where indicated. Final production source is `2685eb7`, final test source is `1f44442`, and HEAD `9415688` changes evidence only.

| Check | Command / scope | Observed result |
| --- | --- | --- |
| Full standalone mobile Jest | `apps/mobile`: `node node_modules/jest/bin/jest.js --watchAll=false --runInBand`, on host with required SQLite/Python child-process permissions | **PASS — 25 suites / 214 tests**, 143.551s, including all 11 review regressions; one completed full run, no source/assertion changes |
| TypeScript | `apps/mobile`: `node node_modules/typescript/bin/tsc --noEmit` | **PASS** |
| Generated API/type drift | `apps/mobile`: `node scripts/generate-api-types.mjs --check` | **PASS**, up to date |
| Fresh Android Hermes export | `apps/mobile`: `node scripts/check-android-bundle.mjs` | **PASS**, `entry-04729d5b4b32140e37a0fedac90fadbb.hbc`, **5,167,792 bytes**; existing script cleans temporary export |
| Independent authenticated HTTP/ASGI -> real SQLite probes | `backend/.venv/Scripts/python.exe .local/b4-rereview-4/http-probes.py current` | 9 completed observation cases; exact F8 counterexample fails closed, F7 remains repaired, current Ripple exact mobile envelope returns **200** with equal hash `ef98230ac02c63e9aa0f39d43d47c70168817c5330b7542d9ff449e7069ed156` |
| Operational evidence/link tests | `backend/.venv/Scripts/python.exe -m pytest backend/tests/unit/test_operational_handoff.py -q` | **3 passed**, 1.68s |
| Hygiene / whitespace / local document links | `backend/.venv/Scripts/python.exe backend/scripts/check_repo_hygiene.py`, `git diff --check`, local review-document validation | **PASS**; 28 checklist rows accepted, HEAD unchanged, application diff/index empty, entry edits preserved, ignored paths unpublished |

The existing Node `punycode` deprecation warning remains visible. The R1.1 T1 guard passes in this fresh full run. Its earlier failures and the previously stopped restricted attempt remain historical evidence; this acceptance does not claim those old runs passed or that the historical T1 follow-up has been independently fixed. No additional full-suite rerun was needed after the completed run passed.

Independent probes use actual authenticated HTTP/ASGI routes with backend in-memory API repositories and actual on-disk SQLite. Scheduling gates do not replace production computation, scope reads, disposal or database closure. A completed observation is interpreted from its recorded data/error, rather than treated as a product-behavior PASS merely because the harness completed. Synthetic receipts and logs remain ignored under `.local/b4-rereview-4/` and the corresponding standalone/Hermes logs. Earlier receipts are preserved. No external user data, Docker or PostgreSQL service was changed.

## Reused evidence and acceptance boundaries

The current full suite reruns the B4 storage/migration, v3 sync/recovery, execution, trusted-clock, security, R1.1 UI/font and B1 conformance suites. The initial review and successive re-reviews supply independent source and handler/SQLite counterexamples and their closure controls. Together these support all 28 [checklist](r1-2-b4-acceptance-checklist.md) rows; the evidence layers are not conflated:

- Populated schema migration, rollback/reopen, WAL/process-kill, snapshots, queued v1/v2 preservation, ACK/pull/recovery and transactional overlay behavior have fresh host SQLite regression coverage. This is not encrypted Android SQLCipher proof.
- Backend, wire contracts and dependencies have no diff since accepted B3 `611f251`; the new three-commit range changes no backend/schema/worker behavior. Existing accepted backend compatibility results and verified native-Linux backend/PG17 CI on production source `2685eb7` are reused. No fresh local full backend/PG run is claimed.
- B4-NATIVE-01 reuses the delivered **Stage E `77c5ac9` Expo prebuild / `:app:compileDebugKotlin` compile receipt** in [implementation evidence §4.2](r1-2-b4-evidence.md#42-verification-matrix-fresh-runs-against-final-source-77c5ac9): `BUILD SUCCESSFUL`, authored clock/crypto registration and compiled clock classes verified. Native plugins, `app.json` and `nativeClockBridge.ts` are unchanged from that baseline. Acceptance of this compile criterion relies on that delivered receipt plus current source/plugin regression checks; it is not a fresh independent Kotlin or device run.
- Physical Android SQLCipher/key/security, force-stop/reboot/deep-sleep behavior, integrated Today SLA and full APK/device E2E remain B6 gates. Screen integration, approved visual migration and native interaction/layout checks remain B5. These are planned later-slice gates, not unresolved B4 findings. Notification delivery/UI remains R1.3.

This is local B4 engineering acceptance. It does not declare the R1.2 milestone complete, the approved design implemented in production screens, a physical-device release validated, or a deployment authorized.

## Independently verified CI provenance

The unauthenticated GitHub API returned HTTP 403 due to its rate limit, and the web reader could not open the run pages. Public GitHub HTML was then read successfully. The **Status = Success**, expected commit links and expected job IDs were independently verified from those pages; raw HTML and parsed receipts remain local. This is fresh verification via a fallback, not a claim that the API request succeeded.

| Workflow | Exact source | Run | Verified job IDs |
| --- | --- | --- | --- |
| Mobile Foundation CI | `1f44442924d05d00594827df06cfd502c5d85a1e` | [49497552608](https://github.com/trquoctoann/TravelPartner/actions/runs/49497552608) | `152379352638` |
| Backend CI Harness | `2685eb71248204f774b6f30952e8ea1b97b92bb7` | [49495322366](https://github.com/trquoctoann/TravelPartner/actions/runs/49495322366) | `152371761939`, `152371762253`, `152371762383` |
| Repository Hygiene Guard | `1f44442924d05d00594827df06cfd502c5d85a1e` | [49497552627](https://github.com/trquoctoann/TravelPartner/actions/runs/49497552627) | `152379351736` |

Production code is identical between `2685eb7` and `1f44442`; the latter splits test fixtures only. HEAD `9415688` changes evidence only. The earlier mobile CI failure on the monolithic fixture remains recorded as historical diagnosis in the implementation evidence; the verified final-source run is successful.

## Next engineering step

Prepare a bounded **R1.2-B5.1 assignment** against accepted B4 `9415688`, using the [DUX-05 handoff](ux/dux-05-implementation-handoff.md): the first presentation slice covers shared design roles, Trips/create/Overview and functional navigation continuations, with the required read-only Today/budget summaries. Keep the accepted Monochrome Journeys layout/palette and existing native/offline/security/domain contracts. Later planning/execution UI slices retain their own scope and checks.

B5 implementation remains a separately bounded assignment; it is not performed or committed in this review. B3 remains accepted at `611f251`, earlier acceptances and ADR-007 Candidate 1 remain settled, and Foundation/JOB-01 discovery is not restarted. DUX-01–04 acceptance and DUX-05 Design-ready status remain intact. Ignored Vietnamese working documents stay local and unpublished.
