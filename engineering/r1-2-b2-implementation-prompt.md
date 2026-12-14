# R1.2-B2 — Gemini Implementation Assignment

Prepared 2026-12-14, Asia/Bangkok, against `6e5eede0a0ef3eb3508606085709741cc11b467b`. **When the owner sends this assignment, implement B2 only.** Complete the authorized batch and evidence, then stop for independent Architect/Reviewer acceptance.

## 1. Entry and preserved work

Work in `D:\Project\TravelPartner`. Read applicable AGENTS.md, actual HEAD/status/history and newer changes before relying on this snapshot.

- R1.1 is accepted at `93fdc28`, ADR-007 Candidate 1 is settled, B0 is accepted at `05c6435`, and B1 is accepted at `6e5eede`. F1–F7 are closed. Read the [B1 review](r1-2-b1-review-2026-12-14.md), [B1 contract](r1-2-b1-domain-contract.md) and [B1 evidence](r1-2-b1-evidence.md). Preserve the 126 shared execution vectors and exact temporal/money/protection behavior.
- Read this [B2 checklist](r1-2-b2-acceptance-checklist.md), [milestone plan](r1-2-execute-solo-implementation-plan.md), especially sections 2, 3, 6/6.1, 8 and the B2/B3/B4 boundaries in section 9, [Sync v2](sync-v2-contract.md), [reliability contracts](reliability-contracts.md), ADR-003/004/005/006/007, current command canonicalizers/handlers, repositories, models, migrations and integration fixtures.
- Read `docs/engineering-guidelines.md` and relevant `docs/requirement.md` clauses locally. Those Vietnamese working documents remain ignored. All implementation, tests, system copy, reports and tracked artifacts must be English, with original Unicode user data preserved.
- Record and preserve existing local edits. At preparation these include the B1 acceptance checklist/evidence, milestone acceptance updates, new B1 review record, the whole `engineering/ux/` working set and `.vscode/`. Do not reset, overwrite or stage those changes with B2. This B2 assignment/checklist may be included unchanged as B2 documentation using explicit path staging.

The parallel UX programme retains its approved concept and separate gates. DUX-04 has a corrected delay flow awaiting its Android installation check. Its prototype data is synthetic. B2 has no product UI implementation dependency on finishing that check.

## 2. Deliverable and boundary

Deliver the **server persistence and authoritative API/Sync foundation for execution**, using the accepted B1 domain.

In scope are migration 0009, normalized Bookings/Schedule Items/Lodgings/Checklist and booking-budget persistence, repository/application adapters, B2 command/read/preview handlers and authorization, Sync v3, deterministic v2 projections and mixed-version coordination, OpenAPI/generated TypeScript types, integration/regression tests and English evidence.

Keep itinerary ownership for scheduling/bookings/lodging/Needs Review, execution ownership for checklist and any bounded server Today projection, finance ownership for booking commitments, and sync ownership for protocol/command coordination. Preserve domain/application/infrastructure/presentation boundaries. Routine DTO/module naming belongs to the implementer.

Excluded are B3 trip lifecycle/settings/boundary command activation, worker business handlers/recurring schedules/compaction jobs, B4 SQLCipher/SyncCoordinator/clock-anchor/native bridge changes, B5 screens/navigation/tokens/assets, B6 APK/device validation, expenses/refunds/Vault/reminder delivery, provider integrations, SDK/dependency upgrades and prototype retirement. Generate client API types without wiring mobile v3 runtime behavior. Preserve v1/v2 clients throughout.

## 3. Sequential implementation stages

Keep one engineering stage active at a time. Source, tests and necessary contract changes travel together.

### Stage A — Contract and migration 0009

1. Write `engineering/sync-v3-contract.md` before implementing the wire behavior. Specify exact B2 command payloads, entity/base-version rules, current source revisions, preview/apply errors, affected-entity receipts, v3 cursor/snapshot keys and ordering, minimal tombstones, initial-zero behavior, money/temporal encoding and idempotency versioning. Keep the accepted v1/v2 fingerprint, cursor, checksum and replay contracts intact. Resolve routine names and pure-to-wire mappings in this document.
2. Chain `0009_r1_2_solo_execution_tables` from `20261209_0008`, using the actual client date for its revision identifier. Add the tables, metadata columns, indexes and constraints required by milestone section 6, plus the persistence needed for `BudgetBookingCommitment`. Update Alembic metadata and `schema_manifest.json` in the same verified stage.
3. Include exact identity/scope, fixity, kind, execution/schedule status, stable item/booking keys, target linkage, version and soft tombstones. Preserve local time seconds, relative-day semantics, fixed UTC instants, DST choices, timezone and tzdb provenance. Minute fields may be derived, but cannot discard the B1-authoritative temporal values.
4. Use composite trip/plan/owner relationships, strict cross-scope validation and the existing acyclic RLS model. `tp_app` uses authorized account context with no hard-delete grant on synced domain rows. `tp_worker` gains no direct access to new private/domain tables, including under spoofed account context. Keep `tp_migrator` ownership and existing worker foundation.
5. Backfill every existing legacy booking/item from plan JSON with deterministic UUIDv5 identities derived from plan/key, row version 1 and exact legacy semantics. Verify counts, stable keys and canonical projection parity before completion. Downgrade re-projects current active normalized rows into the legacy fields before dropping the new tables. Use populated, supported legacy records for two full upgrade/downgrade cycles. Fail explicitly on inconsistent data without silently dropping records.

### Stage B — One authority, repositories and v2 coordination

1. Make normalized bookings/schedule items authoritative for reads, invariants, domain adapters and both writer families. Plan JSON arrays become deterministic, server-derived v2 projections refreshed in the same transaction. Do not allow independent writes to those arrays or choose between competing sources based on request version.
2. Update existing `trip.finalize_route`, `plan.structure.apply`, `plan.dates.materialize` and other relevant accepted plan-writing paths. Load normalized data, run the existing domain, diff by stable keys, insert/update/soft-tombstone rows, increment changed row versions, regenerate legacy projections and emit all affected entities atomically.
3. Preserve execution-only metadata on surviving rows, including DONE/SKIPPED state, notes, warning dismissals and segment transport overrides. Retain legacy HardBooking/Needs Review/materialization behavior and stable identities. Return affected scheduled places to the correct Backup/Unscheduled state without deleting the Place.
4. Plan-coupled v2/v3 mutations lock Trip before TripPlan in consistent order. Validate source row versions and current active leg/day/day-trip relationships. A preview-impacting v3 change increments plan_revision and invalidates an older v2 structural preview. A v2 structural/materialization change bumps affected normalized versions so older v3 item writes reject. Pure execution status/dismissal changes follow section 6.1 without unnecessary structural revision increments.
5. Checklist operations use existing trip authorization and their row versions. Unrelated checklist work must not depend on resolving a different plan aggregate's conflict. Preserve transaction isolation and avoid introducing a second client/server queue authority.

### Stage C — Authoritative B2 commands and reads

Register B2 actions explicitly in the deny-by-default authorizer and sync dispatcher. Implement only the B2 families from milestone section 3.2.

- `schedule.item.create/update/delete/set_status/pin_toggle`
- `schedule.ripple_shift.apply`, `schedule.disruption.apply`, `schedule.transport.switch`
- `booking.upsert/cancel`, `needs_review.resolve`
- `lodging.upsert/delete`
- `checklist.item.create/update/set_status/delete`

1. Bind typed input to authorized persisted entities. Reconstruct B1 context from current scoped records and explicit valid manual overrides. Client-supplied snapshots, totals, ownership, timestamps, availability or hashes cannot replace authoritative state or permissions. Missing hours/travel/location/price remain explicit unknowns.
2. Expose the three non-mutating preview POSTs and the schedule/bookings/lodgings/checklist/conflicts GETs in section 3.3. A server Today projection is optional in this batch and must remain read-only. Listing/opening a trip never activates it. Reject forbidden lifecycle/terminal-state mutations through existing policy/domain rules.
3. Preview/apply uses `execution-rules/v1` and B1's complete canonical input hash/source revisions. Apply rebuilds and recomputes against current locked records inside the write UoW. Revision/hash/material-input drift returns `409 REPREVIEW_REQUIRED` with a fresh authorized bundle/impact preview and zero partial changes. A client-visible hash provides no authorization. No new signing-token service is required.
4. Map B1 effects deliberately into normalized rows, Wishlist/Backup, Needs Review, booking detach intent and budget changes. Preserve fixed/pinned/DONE/unrelated records and explicit per-item decisions. Retaining Needs Review keeps the Red finding. Enforce the 1,000-item cap under concurrent writes, with no truncation. Keep invalid/foreign/empty IDs distinct from null/omitted values.
5. Booking create/edit/cancel and linked HardBooking rows, Needs Review and finance effects commit together. Persist booking commitments using accepted money/FX helpers, replacing the linked estimate once in CurrentForecast. Preserve InitialTargetBaseline and user estimate history. Cancellation restores the accepted estimate fallback. Main-ticket inclusion conflicts fail closed. ActualSpending remains separate.
6. Manual checklist completion never creates a booking. Persist only the B2-owned booking/checklist invalidation/cancellation outbox intents required by the plan, in the source transaction, with ADR-007 generation/deduplication and past-milestone guards. Document the source revision/generation mapping. Do not enable business schedules or implement notification delivery.
7. Domain writes, row revisions, derived projections, budget, sync receipts, idempotency completion, audit and required outbox intents share one transaction. Audit/outbox failure rolls everything back. Persist booking confirmation references using the established encryption/redaction policy. Keep personal notes, confirmation references and other private fields out of logs, audit metadata, metric labels and persisted idempotency response bodies. Use existing authorized replay hydration and allowlists.

### Stage D — Sync v3 and durable replay

1. Support protocol versions 1, 2 and 3 using the existing negotiation boundary. New execution commands require v3 and fail on v1/v2 with `426 SYNC_PROTOCOL_UNSUPPORTED` and the applicable supported-version response. Keep existing command semantics and fingerprints valid for every old queued operation.
2. Use canonical `v3:<commit_xid>:<change_seq>` domain cursors with existing integer bounds. A nonzero bare/v2 cursor on v3 changes returns `410 SYNC_CURSOR_EXPIRED`, resync_required and safe pending entitlement/control information. Test initial zero, malformed/overflowing cursors and cross-version cursors. Control cursors remain protocol-independent.
3. V3 changes/snapshot include the four new entity families and minimal tombstones with stable ordering. Specify the exact JCS checksum object and golden hashes. V1 and v2 retain their prior snapshot shapes/checksums and protocol filtering, while their existing plan DTOs reflect the derived legacy projections.
4. Preserve REPEATABLE READ/READ ONLY snapshot consistency, safe_xmin visibility, RLS-scoped snapshot hydration and commit-safe changes pagination. One source command emits all required entity changes with the same origin_operation_id and commit_xid.
5. Lost-ACK replay reauthorizes first, does not execute a second mutation and preserves the committed_version for each receipt even after intervening writes or compaction fallback. Preserve exact old v1/v2 replay fingerprints and current fencing. Do not expose a stale session or revoked scope's payload through replay/conflict extensions.

### Stage E — Integration, compatibility and evidence

Run meaningful tests against real PostgreSQL 17 using the existing guarded test environment. Record fresh versus reused checks accurately. Preserve user services/data and restore any test-only environment/service changes.

Required integration coverage includes populated migration reversibility and metadata parity, two-account RLS/composite-FK isolation, worker denial, concurrent 999-to-1,000/1,001 item writes, atomic audit/outbox failure, booking/estimate anti-double-count and cancellation, exact B1 field round-trips, current-basis previews, lost ACK and v1/v2 replay, tombstones and snapshot checksums. Test both operation interleavings for competing writers while retaining the Trip-then-Plan lock order.

The mixed-writer suite must prove a v3 booking/item change rejects a stale v2 structural apply with REPREVIEW_REQUIRED, a v2 structural change rejects a stale v3 row version with VERSION_CONFLICT, surviving DONE metadata is preserved, removed items cannot be mutated, and all normalized/projection/budget/sync changes converge atomically.

Use the locked tools from their correct working directories.

- Backend Ruff lint/format, strict mypy for linux/win32, complete fast pytest, complete real PostgreSQL integration, migration drift and architecture/security tests.
- OpenAPI export plus generated TypeScript regeneration/check, mobile TypeScript, full Jest including existing font-layout and B1 conformance/Hermes proofs, Android Hermes export and existing CI workflows.
- Keep all 126 B1 vectors and 600 seeded cases passing. Add integration assertions for F1–F7 persistence/preview boundaries. Do not weaken existing expected results or suppress warnings to obtain a pass.
- Existing R1.1 test-reliability follow-up T1 is recorded in the B1 review. Preserve any failure and unchanged rerun evidence. Do not broaden this batch into unrelated native UI changes.
- Repository hygiene, submitted/staged whitespace checks, English artifacts and explicit staging. Docker/native-Linux runtime evidence is distinguished from local Windows tests and static Linux-target mypy.

Create `engineering/r1-2-b2-evidence.md`, mapping every checklist row to actual code/tests, exact commands/counts, migration cycles, test DB/role isolation, observed concurrency/replay outcomes, OpenAPI/type generation, ordered commits and full CI head/run/job provenance. Provide the final Sync v3 contract and documented adapters. Report unavailable checks honestly and complete independent work before handing off.

## 4. Git and stop conditions

When implementation is assigned, follow the existing verified-stage Conventional Commit/push policy for B2-owned paths, using explicit staging and inspected staged diffs. Preserve all pre-existing acceptance/UX edits. Use the actual client time after the latest commit and existing project identity, without rewriting history or fabricating historical gaps. No commit or push is executed by this planning handover.

Finish **READY FOR INDEPENDENT REVIEW**. Do not self-accept B2, start B3–B6, retire prototypes, change the approved UI, deploy cloud resources or reset unrelated work. Report a concrete requirement contradiction if one requires changing an accepted security/domain/wire contract. Resolve routine in-scope engineering choices autonomously.
