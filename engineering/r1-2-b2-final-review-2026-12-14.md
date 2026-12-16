# R1.2-B2 — Final Independent Review and Local Acceptance

2026-12-14, Asia/Bangkok. Reviewed source `2cd7fdac5b6cc5a86191c1d9c2505a8c9666e72d` and evidence-only `bbbea016ec9a27ee3436ac89bb703b347809efb0`, against `b3afd7f23712404bf099cce0efcf4d33aab76169`. **ACCEPTED LOCALLY at `bbbea016` (application source `2cd7fda`). F1–F7 are CLOSED. No new blocking or nonblocking finding was identified in this review.**

This accepts the bounded B2 server persistence/API/Sync v3 batch after independent evaluation of the implementation, submitted evidence, prior review history and fresh checks. It does not accept the whole R1.2 milestone or imply B3–B6 implementation. R1.1/B0/B1 acceptance and existing platform deferrals remain intact.

The [initial review](r1-2-b2-review-2026-12-14.md), [first](r1-2-b2-rereview-2026-12-14.md), [second](r1-2-b2-rereview-2-2026-12-14.md), [third](r1-2-b2-rereview-3-2026-12-14.md) and [fourth re-review](r1-2-b2-rereview-4-2026-12-14.md) retain historical observations and receipts. The [checklist](r1-2-b2-acceptance-checklist.md) records PASS for all 22 rows, supported by the [evidence matrix and remediation addenda](r1-2-b2-evidence.md). No applicable AGENTS.md was found. Existing local checklist/milestone/review work and user `.vscode/` were preserved unstaged.

## F7 closure

The fix validates materialized wall-clock/offset/UTC identity and policy consistency before using stored provenance. Drifted FIXED_INSTANT authority is evaluated before substituting a freshly probed candidate, preserving the confirmed UTC cutoff for the original gap-to-unambiguous case. Incompatible provenance fails closed. FIXED_LOCAL wall-clock behavior, default REJECT and prior fold/gap controls remain intact. Local cutoff display derives from the authoritative instant.

Independent reproduction uses the same invariant-valid plan and real production materialization functions as the fourth review, followed by the ordinary production command handler. With an explicitly labelled simulated updated timezone provider:

| Interval relative to confirmed 07:00Z departure | Fresh result |
| --- | --- |
| 07:05Z–07:15Z, after departure | 422 DAY_TRIP_RETURN_WINDOW_EXCEEDED; schedule rows and plan unchanged |
| 06:45Z–07:00Z, exact equality | 201; UTC endpoints and confirmed cutoff preserved |
| 06:00Z–06:10Z, before departure | 201; confirmed cutoff preserved |

The original and updated providers both select 07:00Z as the bound. Updated local display becomes 02:00 while confirmed UTC stays unchanged. This is a simulated rule update, not a live New York law or IANA change. This independent probe uses an in-memory transaction seam; the submitted regression additionally exercises real HTTP handlers, preview and locked Apply with simulated providers. No real PostgreSQL timezone-upgrade test is claimed.

The new regression generates NEXT_VALID and SHIFT_FORWARD records through real materialization, covers multiple updated fixed-offset providers, equality/earlier controls, ordinary item/booking rejection, preview/Apply no-write behavior, corrupted/stale provenance and retained FIXED_LOCAL semantics. Its conservative review-required outcome for unverifiable drift avoids inventing a replacement cutoff. B1 domain/rule/hash source, OpenAPI, generated contracts, dependencies and mobile application source are unchanged by these two commits.

## Finding closure ledger

| Finding | Final disposition |
| --- | --- |
| F1 — ordinary Red conflicts bypassed | CLOSED; rejection, explicit Needs Review and lawful conflict-only clearing regressions pass |
| F2 — transport budget effect dropped | CLOSED in the first re-review; fresh finance/rollback/replay regressions pass |
| F3 — exact DayTrip day/window bypass | CLOSED; ordinary and proposed execution bounds, including no-partial-write rejection, pass |
| F4 — wishlist projections | CLOSED in the first re-review; fresh surviving-visit/replacement/move regressions pass |
| F5 — orphaned Needs Review promotion | CLOSED; metadata rename preserves parked scope and unresolved booking state |
| F6 — valid cross-fold booking rejected | CLOSED; valid interval succeeds and genuine overflow still rejects |
| F7 — confirmed/unresolved cutoff authority | CLOSED; original EARLIER/LATER/unresolved cases and remaining gap-resolved FIXED_INSTANT drift case pass |

Fresh independent HTTP/PostgreSQL controls reconfirm F3 rejection without writes, F5 parked-state preservation, F6 valid-fold acceptance/late rejection, and F7 unresolved/confirmed EARLIER rejection with zero rows versus confirmed LATER acceptance. Earlier findings retain their original scope.

## Fresh reviewer verification

| Check | Result |
| --- | --- |
| Ruff lint / format | PASS; 265 files formatted |
| Strict mypy Linux / Windows | PASS; 255 source files each |
| Full fast backend | 374 passed, 68 deselected, 64.61s; one existing Starlette/httpx deprecation warning |
| Full PostgreSQL integration | 68 passed, 220.66s; 15 existing xid8/geometry reflection warnings |
| Independent model/handler and HTTP/PG controls | PASS, within the scopes above |
| OpenAPI export / generated API types | PASS, up to date |
| Mobile TypeScript / full Jest | PASS; zero type errors, 19 suites / 175 tests, 67.13s on first run |
| Hygiene / final preservation checks | PASS; tracked-file and engineering-directory scans, 182 local links/anchors, document/source whitespace, unchanged reviewed HEAD and empty application diff/index |

Full suites include migration/backfill/downgrade/metadata drift, RLS/privacy, mixed v2/v3 concurrency, rollback/replay/snapshot/finance, architecture boundaries, 126 B1 vectors and 600 seeded scenarios. Commands use locked backend tools: `ruff check src tests scripts migrations`, `ruff format --check src tests scripts migrations`, `mypy --platform linux src tests scripts`, `mypy --platform win32 src tests scripts`, `python -m pytest tests -m 'not integration' -q`, and root `backend/.venv/Scripts/python.exe -m pytest -c backend/pyproject.toml backend/tests/integration -q`. OpenAPI: `python scripts/export_openapi.py --check`. Mobile: `node scripts/generate-api-types.mjs --check`, `node node_modules/typescript/bin/tsc --noEmit`, `node node_modules/jest/bin/jest.js --watchAll=false --runInBand`.

Python/networked checks ran outside the sandbox from the start because prior reviews established stalled child launches there. No interrupted run or assertion failure occurred in these suites. No T1 act-warning failure occurred; earlier T1 receipts remain historical evidence. Reviewer receipts remain ignored under `.local/b2-f7-final-*`.

Public GitHub API metadata independently verifies successful [backend/DB/container-security CI](https://github.com/trquoctoann/TravelPartner/actions/runs/49270237885) and [hygiene CI](https://github.com/trquoctoann/TravelPartner/actions/runs/49270237874) on full source SHA `2cd7fdac5b6cc5a86191c1d9c2505a8c9666e72d`. Backend jobs `151586319852`, `151586319801`, `151586319311`, and hygiene job `151586319230` succeeded. Evidence-only HEAD is not substituted for source provenance. Mobile CI was path-filtered out; no new Linux-mobile receipt is claimed.

Prior verified Android Hermes export `entry-8b516bb9863bcc06ad97524e671f4d7c.hbc` (4,683,552 bytes) is reused for unchanged mobile source/contracts/dependencies. No new export/APK/device result is claimed. Existing platform deferrals remain unchanged.

## Preservation and next step

Real PostgreSQL work used guarded `travel_partner_test` only. Independent fixtures ran sequentially after integration and cleaned in `finally`. Development DB revision `20261009_0001` and four information_schema public tables match before/after. PostgreSQL/Docker Desktop were restored to their observed prior stopped state; final observation confirms docker-desktop Stopped and no port-5432 listener. No application/test fix, staging, commit or push belongs to this review. Ignored local Vietnamese documents remain unpublished.

The B2 predecessor gate for B3 is satisfied. **Next: prepare the bounded R1.2-B3 assignment/checklist for trip lifecycle/settings/boundary commands and Candidate 1 worker business handlers, including recurring schedule enablement, compaction and TZDB audit.** Do not restart Foundation/JOB-01 discovery. B3–B6 retain their own implementation and acceptance gates; B2 acceptance does not activate worker business schedules.

The separate UX programme remains visible: DUX-01–DUX-04 acceptance and the DUX-05 Design-ready handoff are preserved. Application UI work follows B3/B4 acceptance and the explicit B5 assignment using the approved concept. No layout or palette change belongs to this acceptance.
