# R1.2-B0 — Independent Acceptance Checklist

Prepared 2026-12-09 (`+07:00`) against `93fdc28afecf083021dcda9d99f6b444631fefd6`. [Implementation assignment](r1-2-b0-implementation-prompt.md) and [ADR-007 v1.0](adr/007-transactional-outbox-and-background-jobs.md) define scope. **Accepted locally at `05c6435` on 2026-12-11 after independent review.** See the [review and verification record](r1-2-b0-review-2026-12-11.md) and [implementation evidence](r1-2-b0-evidence.md) for assertion mapping and execution provenance.

## 1. Entry decisions already satisfied

- [x] R1.1 accepted locally at `93fdc28`, with platform deferrals retained; prior P2 retirement coverage and layout-test citation findings closed. Acceptance is recorded in [R1.1 evidence §6.7](r1-1-explore-and-plan-evidence.md#67-final-local-acceptance-record-2026-12-09).
- [x] JOB-01 isolated spike accepted locally at `28be72d`; eight-experiment evidence reused as the production target, without restarting discovery.
- [x] ADR-007 accepted for **Candidate 1 production design** on 2026-12-09. This is an architecture decision, not B0 implementation acceptance or deployment approval.
- [x] Implementation assignment given to Gemini; actual starting HEAD/worktree and any newer changes recorded. Only B0 is in scope.

## 2. Role and schema checks

| ID | Required proof | Evidence to attach | State |
| --- | --- | --- | --- |
| B0-DB-01 | Fresh and existing-volume bootstrap creates `tp_worker` without superuser/BYPASSRLS/DDL/role-inheritance/default grants. Migration still runs under non-CREATEROLE `tp_migrator`. API connects as `tp_app`, worker as `tp_worker`; wrong-role runtime configuration fails closed. | Bootstrap/config tests and actual PostgreSQL role/membership/ACL inspection, including default privileges | PASS |
| B0-DB-02 | `0008` adds queue states and mutually consistent cancelled/resolved/lease/completion fields, `job_schedules`, lifecycle fields/index. Existing app defaults confer no schedule access. Exactly five intended worker functions are installed, owned by `tp_migrator`. | Positive/negative CHECK/index/ownership/grant tests | PASS |
| B0-DB-03 | Two populated `0007 -> 0008 -> 0007` cycles preserve representable domain/queue rows and old privileges; final upgrade succeeds. Unsupported B0-only downgrade states fail atomically without reactivating/deleting work. Zero Alembic/ORM/packaged-manifest drift at final head. | Revision sequence, fixture categories, retained row/field comparisons, downgrade negative case, metadata/manifest results | PASS |
| B0-SEC-01 | Actual `tp_worker` has only queue/schedule DML, append-only audit SELECT/INSERT, version read and five function EXECUTEs. No direct domain/private access, even with forged victim `app.account_id`/account actor context. No `SET ROLE` escalation. Actual `tp_app` cannot execute any worker function or access schedules. Both roles cannot UPDATE/DELETE/TRUNCATE audit. | Full positive/negative role matrix; PostgreSQL `42501` denials, not empty-result substitutes | PASS |
| B0-SEC-02 | Functions use fixed safe search path/qualified objects; no runtime CREATE in searched schemas, generic SQL/table selection or arbitrary status mutation. Missing/non-system/non-empty account context, mismatched audit actor and invalid limits/inputs fail closed. Correct system calls succeed. | Function catalog/ACL proofs and parameter/context tests under both roles | PASS |

## 3. JOB-01 invariant replacement checks

Each row needs assertion-level mapping to replacement tests and fresh execution against production code/functions under `tp_worker`. Retain the spike until all eight rows and required platform proofs are complete. Test fixtures may seed source/effect records; they may not substitute prototype algorithms for production behavior.

| ID / Source | Required assertions | State |
| --- | --- | --- |
| B0-JOB-01 / EXP-JOB-01 | Execute all four operations through the five production functions/adapters: cross-account due lifecycle transition, compaction, tzdb discovery, operational retention. One version/sync/system-audit effect per valid transition, owner v2 pull visibility, full private/direct-domain and `tp_app` function denials including spoofed context. | PASS |
| B0-JOB-02 / EXP-JOB-02 | Preserve 20-job mixed workload: 4 transient succeed on attempt 3, 3 permanent + 3 unknown quarantine in one attempt, 10 valid complete within two polls. Verify bounded exponential jitter, no head-of-line blockage, no raw JWT/DSN in stored errors/logs. Existing fencing/rollback tests remain meaningful. | PASS |
| B0-JOB-03 / EXP-JOB-03 | Same-generation dedup and durable `A -> B -> A` for lifecycle and reminder helpers; gen1 already leased before gen3 supersedes it; stale handler has zero effects and gen3 succeeds once at A. Aggregate-wide default cancellation covers both intent kinds, preserves unrelated aggregates, suppresses past milestones, and rolls back with source mutation/replacement enqueue on failure. | PASS |
| B0-JOB-04 / EXP-JOB-04 | 500 future + 20 due jobs: no early future claim, all due work executes without starvation; due-only pending/age gauges and exactly 500 future gauge; future-only queue causes no stale-due false alert. | PASS |
| B0-JOB-05 / EXP-JOB-05 | Real CLI path lists sanitized metadata; unconfigured/unauthorized/fabricated CLI identity rejected without changes; ordinary app principals denied. Authorized replay succeeds once, discard becomes terminal with correct timestamps; actor/reason audit atomicity, audit-failure rollback, wrong-state and repeated mutation guards; standing DLQ count `2 -> 1 -> 0`. | PASS |
| B0-JOB-06 / EXP-JOB-06 | Real OS worker processes execute production runtime/primitives: handler longer than twice lease with at least two renewals; Worker 1 hard-killed and Worker 2 lease-reclaims with exactly one effect and stale ACK/retry/DLQ/renew fenced. Four fault modes (lease loss, renewal exception, renewal timeout, outer cancellation) each cancel **and join** owned tasks within the bounded test window (target <=1s), preserve cancellation and yield zero post-loss effects. Handler timeout and shutdown cleanup also proved. | PASS |
| B0-JOB-07 / EXP-JOB-07 | Two concurrent scheduler instances, six-day outage: A `PLANNING -> ACTIVE`, B elapsed start/end `PLANNING -> COMPLETED`, C `ACTIVE -> COMPLETED`, D `EXPLORING` untouched; repeats/stale versions no-op, no duplicate versions/sync/audit. Reject premature completion, deleted/inactive-owner/terminal cases. Prove safe xmin **and live-retention xid** compaction bounds with backdated out-of-order row and retained tombstones/live lifecycle cursor. Non-destructive tzdb audit leaves stored materialization unchanged. Retention preserves unexpired >=180-day idempotency, PENDING/LEASED/DEAD_LETTER jobs, audit and domain/Vault data; respects source-outbox FK dependencies. | PASS |
| B0-JOB-08 / EXP-JOB-08 | Live private `/metrics` and `/health/live`; standing DLQ/leased/future/overdue/lag values survive restart and remain accurate. Lifecycle totals/oldest lag stay correct beyond the discovery item limit (including >500 and empty sets). Failed DB collection does not falsely clear gauges or advance last-success timestamps. Bounded label normalization, no IDs/PII/secrets, worker series well below 500/global <10,000 budget. Verify target-down, persistent DLQ, scheduler staleness and overdue alert behavior using actual rules, with B3 activation status documented. | PASS |

## 4. Process and platform checks

| ID | Required proof | State |
| --- | --- | --- |
| B0-OS-01 | Production scheduler occurrence enqueue/advance and fencing survive concurrent claims/crashes without duplicate useful work. Stop prevents new scheduler/dispatcher work and runner slots. No transaction/row lock held over handler/network I/O. | PASS |
| B0-OS-02 | Actual Linux POSIX `SIGTERM` during a multi-job batch drains only the active slot and exits cleanly; remaining work pending, all tasks/pools/server joined/closed. Linux hard-kill/reclaim proof and CI execution are recorded. Windows SIGBREAK/typecheck/mocked signal alone cannot close this row. | PASS |
| B0-OS-03 | Initial business schedules are disabled until B3 real handlers/source hooks exist; no stub success or accidental UNKNOWN_HANDLER churn. B0 SQL/adapters tested directly through harness glue are distinguished from pending deployed B3 orchestration. | PASS |

## 5. Regression, data and evidence checks

- [x] Ruff lint/format, strict Linux and Windows mypy, full fast backend suite and full real PostgreSQL integration suite pass at the submitted range. Record actual commands/counts; do not retain baseline counts as a new result.
- [x] OpenAPI and generated mobile API types have no drift. No HTTP/sync/mobile contract change or `0009`/Sync v3 implementation is hidden in B0.
- [x] Compose configuration, role bootstrap, operator CLI, live telemetry and alert checks cover the changed paths. Required Linux/CI results are linked with exact commit provenance; missing results remain NOT RUN/PENDING.
- [x] Reliability/monitoring/recovery/operations docs match source, including safe operator identity/reason, bootstrap on existing volumes, forward repair, scheduler activation and remaining B3 gates.
- [x] Evidence includes original experiment -> assertions -> production test/function mapping. Any unclosed row retains JOB-01 spike and blocks B0 acceptance; Money/Vault prototypes remain untouched.
- [x] Before/after DB/service state recorded; destructive tests only target guarded local `travel_partner_test`; `travel_partner` data/schema and unrelated services unchanged; initial service state restored even on failure. Worker test URL/subprocesses use equivalent target guards. No credentials or raw sensitive artifacts published.
- [x] Git hygiene/diff checks pass; only English engineering/implementation artifacts included; `docs/`, `.local/`, `.vscode/` and unrelated user changes excluded. No fabricated test times, blanket staging, rewritten history or scope creep.
- [x] English evidence report identifies commit range, commands/cwd/environment, fresh/reused and local/remote/platform layers, actual results, cleanup and residual gates. Gemini stops ready for independent review and does not self-accept or start B1.

## 6. Reviewer decision

**Current decision: ACCEPTED LOCALLY at `05c6435ae074e9264faecb04546e5e4ea59f5b19` (2026-12-11).** Independent review closed F1 startup cancellation cleanup and F2 DLQ scenario clock consistency with no new actionable findings. Fresh reviewer checks: 343 fast tests, 58 real PostgreSQL integration tests, lint/format, both mypy targets and contract/hygiene checks passed. Public GitHub API verification confirms successful Linux backend, DB integration, container/security and hygiene jobs at both `921fdc1` and `05c6435`. See the [review record](r1-2-b0-review-2026-12-11.md) for exact commands, CI links and cleanup. B1 is the next bounded batch; B3 business schedules/handlers remain disabled/unimplemented. No deployment or device/cloud acceptance is implied.

Separate product gate: the UX programme has its own acceptance record in [milestone plan section 11](r1-2-execute-solo-implementation-plan.md#11-parallel-ux-programme-independent-gate). It is set aside for this engineering review; B0 acceptance neither reopens it nor authorizes UI implementation.
