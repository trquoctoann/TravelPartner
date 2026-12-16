# R1.2-B3 — Final Independent Review and Local Acceptance

2026-12-15, Asia/Bangkok. Reviewed exactly the two newest commits after `c48936ef13631b24a872b1f83890cba88a96e5e7`: source `5f901ba21794db36f4618925f53f3f7e2bedd61b` and evidence-only HEAD `611f2514b67c086d1b8388cfd72c8b44923cd0af`. **ACCEPTED LOCALLY at `611f251` (source `5f901ba`). B3-F1–F5 are CLOSED; all 24 checklist rows PASS. No new blocking or nonblocking finding was identified in this review.**

The [initial review](r1-2-b3-review-2026-12-15.md) and [first re-review](r1-2-b3-rereview-2026-12-15.md) retain historical observations and receipts. This final decision covers the bounded [B3 assignment](r1-2-b3-implementation-prompt.md), all 24 [checklist](r1-2-b3-acceptance-checklist.md) rows and the submitted [evidence matrix/addenda](r1-2-b3-evidence.md). It does not accept all of R1.2, deploy an environment or start B4–B6. R1.1/B0/B1/B2 acceptance and existing platform deferrals remain intact.

No applicable AGENTS.md was found in ancestors or the affected tree, including hidden instruction paths. Entry reviewer/checklist/milestone edits, historical review records, user `.vscode/`, approved UX and ignored Vietnamese/local working documents are preserved unstaged. No application/test fix, staging, commit or push is performed by this review.

## B3-F5 closure

The fix introduces a shared completed-history predicate and carries preserved item keys through schedule-item evaluation, materialized-event classification and locked Apply. Ordinary DONE history is immutable. Past DONE HardBookings retain history, while future HardBookings still enforce B3-F2 protection for execution-only DONE/SKIPPED. The Apply guard also excludes preserved history from parking and materialized cleanup when other future activities require explicit parking.

The independent review reuses the original real-HTTP/PostgreSQL reproduction, including actual `plan.dates.materialize` rather than fixture-seeded materialization. At controlled time **2026-12-15 09:00Z**, the completed Day-1 activity's confirmed interval is **07:30–08:00Z**. Moving the trip start to **Dec 16 07:00Z** must:

- Return no completed-item or materialized impact and require no schedule decision.
- Apply successfully without a parking decision, changing only the trip.
- Preserve the normalized SCHEDULED/DONE item, day 1, version 3, confirmed UTC/local/provenance fields and complete materialized record byte-for-value, with no Needs Review entry.
- Preserve the equivalent non-materialized control at version 2.

The reviewer harness asserts exact before/after equality of the normalized item, materialized records and Needs Review rows for both cases. **PASS:** both previews have empty impact sets and require no decision; both Apply operations return 200 and preserve exact before/after data. The normalized confirmed UTC remains 07:30Z and the materialized record retains its local time, timezone, offset, fold and tzdb provenance. No spurious Needs Review entry is created.

Submitted unit/API/real-PG regressions additionally cover mixed completed history, future PLANNED impact, unaffected Day-3 items and an in-range future HardBooking. Missing parking confirmation rejects without writes; explicit parking affects only the valid future item, preserves history/materialization/unaffected versions, emits only the correct affected/sync entities and maintains derived projection parity. Future HardBooking shortening protection retains its existing separate SKIPPED/DONE regression.

## Finding closure ledger

| Finding | Final disposition |
| --- | --- |
| B3-F1 — restored reminder generation collision | CLOSED; disjoint restoration namespace and monotonic trip restore generation; booking/checklist round trips, repeat restore and replay under real PostgreSQL uniqueness pass |
| B3-F2 — Skip bypass of active HardBooking protection | CLOSED; future linked/unlinked HardBookings stay protected for execution-only SKIPPED/DONE; lawful cancellation, past and settled boundary/lodging controls retained |
| B3-F3 — ordinary/materialized boundary impacts ignored | CLOSED; missing decision rejects; explicit Needs Review parking reconciles normalized rows, wishlist, materialization, plan projection and sync atomically |
| B3-F4 — TZDB post-recheck publication race | CLOSED; migration 0011 holds canonical Trip-before-Plan locks through effect commit within the same five-function privilege boundary; edit/cancel/delete and duplicate-worker controls pass |
| B3-F5 — completed history parked/stripped | CLOSED; independent original real-HTTP/PG reproduction/control and submitted mixed-history regressions pass, preserving item/provenance/projection/sync authority |

## Acceptance coverage

The implementer evidence maps every checklist ID to concrete source, commands and tests; independent review combines the two earlier reviews with the final source diff, production-path checks and verified CI. The following groups cover all 24 rows:

| Checklist rows | Evidence assessed |
| --- | --- |
| SCOPE, WIRE, HAND | Ordered source/evidence commits, strict v3 codec/authorization, projections, preserved local work and English scope handoff |
| STATE, RESTORE, BOUNDARY, PREVIEW, SETTINGS | State matrix, exact activation/restore/boundary times, child rehydration, settings-driven conflicts, current locked previews and B3-F1/F2/F3/F5 regressions |
| SYNC, TXN, GEN, RACE | v1/v2 compatibility and v3 user/worker DTOs, committed receipts, rollback/replay, source generations, manual/worker races and B3-F1/F4 interaction controls |
| WORKER, CATCHUP, PRIV, SCHED, DEFERRED | Default real-handler composition, actual tp_worker execution, outage/fair progress, exact five definer functions/RLS, enabled recurring schedules, observable durable R1.3 holds |
| COMPACT, TZDB, RETENTION, MIG, OPS | Safe-xmin/live-retention compaction, non-destructive temporal audit and current revision publication, bounded eligible retention, populated forward/reverse migration cycles/manifest parity and recovery/rollback/metrics contracts |
| REG-01, REG-02 | Fresh backend/static/PG and contract/mobile checks, exact CI source provenance, historical T1/platform limits and data/service preservation |

## Independent verification

| Check | Reviewer result |
| --- | --- |
| Ruff lint / format | PASS; 277 files already formatted |
| Strict mypy Linux / Windows | PASS; 265 source files each |
| Full fast backend | PASS; 400 passed, 75 deselected, 86.36s; one existing Starlette/httpx deprecation warning |
| Full real PostgreSQL integration | PASS; 75 passed, 18 existing xid8/geometry reflection warnings, 293.98s; includes populated migration cycles/manifest/privileges and B3-F1–F5 interaction/concurrency regressions |
| Independent original reproduction/control | PASS; real HTTP/PG, existing date-materialization flow and exact before/after equality for materialized history and non-materialized control |
| OpenAPI / generated API types / standalone TypeScript | PASS; no drift/type errors |
| Full mobile Jest | PASS; 19 suites / 175 tests, 72.368s on first standalone reviewer run; no T1 act-warning failure; existing Node punycode deprecation retained in log |
| Final hygiene/docs/preservation checks | PASS; tracked-file and engineering-directory hygiene scans, 173 local links/anchors, document whitespace and `git diff --check`; all 24 checklist rows PASS, reviewed HEAD unchanged, application diff/index empty and ignored docs unpublished |

Commands use locked tools: backend `ruff check src tests scripts migrations`, `ruff format --check src tests scripts migrations`, `mypy --platform linux src tests scripts`, `mypy --platform win32 src tests scripts`, `python -m pytest tests -m 'not integration' -q`, `python scripts/export_openapi.py --check`; root `backend/.venv/Scripts/python.exe -m pytest -c backend/pyproject.toml backend/tests/integration -q`; mobile `node scripts/generate-api-types.mjs --check`, `node node_modules/typescript/bin/tsc --noEmit`, `node node_modules/jest/bin/jest.js --watchAll=false --runInBand`. Runtime sockets/processes use the established sandbox exception. Reviewer harnesses/logs are ignored under `.local/b3-f5-review-*`.

Read-only public GitHub API metadata independently verifies all-success [backend/DB/container-security CI](https://github.com/trquoctoann/TravelPartner/actions/runs/49453964192), jobs `152234156849`, `152234157283`, `152234157398`, and [hygiene CI](https://github.com/trquoctoann/TravelPartner/actions/runs/49453964305), job `152234157292`, at exact source `5f901ba21794db36f4618925f53f3f7e2bedd61b`. These include native-Linux/POSIX worker and fresh container evidence; Windows static Linux-target mypy is not substituted for Linux runtime proof. Evidence-only HEAD `611f251` is distinguished from the tested source.

Mobile/contracts/dependency paths are unchanged from `6bef1ed` (`git diff --exit-code 6bef1ed..HEAD -- apps/mobile contracts package.json pnpm-lock.yaml`). Retained successful [mobile/Hermes CI](https://github.com/trquoctoann/TravelPartner/actions/runs/49449068989), job `152217682397`, is explicitly attributed to `6bef1ed`. The prior local Hermes export `entry-8b516bb9863bcc06ad97524e671f4d7c.hbc` (4,683,552 bytes) is reused; no fresh local export/APK/device result is claimed. The implementer records a known T1 act-warning contention failure followed by a clean standalone run; that receipt remains historical, not erased by later success. TZDB tests use a labelled simulated provider with real worker/PG transactions; no upstream tzdata upgrade or actual notification delivery is claimed.

## Preservation and next step

Real PostgreSQL checks target guarded `travel_partner_test` only. The full suite and independent probes ran sequentially; probe fixtures cleaned in `finally`. Development DB summaries match before/after: revision `20261009_0001`, four information_schema public tables and 8,500 spatial_ref_sys rows. PostgreSQL/Docker Desktop were restored to their observed initial stopped state; final observation confirms docker-desktop Stopped and no port-5432 listener. No volume was recreated or development database migrated. Ignored `docs/`/`.local/` material remains unpublished.

The B3 predecessor gate for B4 is satisfied. **Next: prepare the bounded R1.2-B4 assignment/checklist** for mobile SQLCipher 2 -> 3 migration, Sync v3/queued-operation compatibility, offline preview/effective state and clock-anchor recovery. Do not implement B4 during this review or reopen Foundation/JOB-01. B5 UI implementation follows B4 acceptance and its explicit assignment using the approved DUX-05 handoff; B6 integrated Android, representative-user/accessibility and retained platform gates remain distinct. Keep the approved layout/palette and all native/offline/security/domain contracts. The existing R1.1 historical-checklist P3 remains nonblocking and is not reopened or silently closed here.
