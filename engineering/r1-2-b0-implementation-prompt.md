# R1.2-B0 — Gemini Implementation Assignment

| Attribute | Value |
| --- | --- |
| Prepared | 2026-12-09, Asia/Bangkok (`+07:00`) |
| Status | Architect-approved batch specification; implementation not started. Preparing this assignment does not execute or authorize code changes in the planning chat. |
| Verified source baseline | `93fdc28afecf083021dcda9d99f6b444631fefd6` (`main`, `origin/main`); no newer commits at preparation |
| Entry decisions | R1.1 accepted locally at `93fdc28`; JOB-01 accepted locally at `28be72d`; [ADR-007 v1.0](adr/007-transactional-outbox-and-background-jobs.md) accepted for Candidate 1 production design |
| Acceptance authority | Independent Architect/Reviewer; Gemini reports ready for review, not self-acceptance |
| Companion | [B0 acceptance checklist](r1-2-b0-acceptance-checklist.md), [R1.2 plan](r1-2-execute-solo-implementation-plan.md) |

## 1. Assignment and startup

When the project owner assigns this prompt, implement **R1.2-B0 only** in `D:\Project\TravelPartner`. Extend the existing PostgreSQL outbox/worker; do not rebuild Foundation, repeat JOB-01 discovery, compare brokers again, or start B1–B6. Complete routine in-scope decisions and verification autonomously. Stop after the evidence handoff for independent review.

Read the current ADR-007, this prompt and its checklist, R1.2 plan §§6, 6.1, 9–10, [JOB-01 evidence](spikes/job-01-evidence.md), [JOB-01 historical plan](spikes/job-01-plan.md), [reliability contracts](reliability-contracts.md), [monitoring](runbooks/monitoring-and-alerts.md), and [recovery runbook](runbooks/failure-recovery.md). Read the local handoffs and engineering guidelines directly where available; never copy the Vietnamese working documents into tracked artifacts. R1.1 acceptance provenance is [R1.1 evidence §6.7](r1-1-explore-and-plan-evidence.md#67-final-local-acceptance-record-2026-12-09).

Check applicable `AGENTS.md`, current status, HEAD, recent history, and all changes since the verified baseline before editing. At preparation no applicable `AGENTS.md` was found and only user-owned `.vscode/` was untracked. Preserve unrelated changes and the planning documents supplied with this assignment. Do not treat an uncommitted planning diff as permission to discard or blanket-stage it. If the owner has not included that diff in an authorized stage, leave it uncommitted and identify it in the report.

## 2. Fixed scope and stage boundaries

Use sequential, meaningful stages; source and tests for the same behavior belong together. Keep one implementation stage active at a time, within the roadmap's maximum WIP of two. Stages are review boundaries, not a mandatory number of commits.

| Stage | Deliverables | Stage exit |
| --- | --- | --- |
| 1 — Role and schema foundation | Role bootstrap, existing-volume/test bootstrap path, Compose worker credential, Migration `0008`, five Candidate 1 functions, ORM metadata and packaged manifest | Populated migration cycles, privilege/function proofs, zero metadata/manifest drift |
| 2 — Queue and worker runtime | Direct enqueue, cancellation/superseding, generation-aware helpers, periodic scheduler, supervised heartbeat/fencing and drain | Transaction/queue, fairness, generation-race and real process/signal evidence |
| 3 — Operator and operational boundary | Sanitized DLQ CLI/policy, standing metrics and health, alerts, contracts/runbooks | Authorization/audit atomicity, live metrics/redaction and alert-rule checks |
| 4 — Coverage and handoff | Eight-experiment assertion map, regression checks, conditional spike retirement, English evidence report | Every checklist row has evidence or an explicit unmet gate; no next-batch implementation |

### 2.1. Stage 1: roles, Migration 0008 and SQL boundary

- Extend `infra/postgres/init/01-roles.sql` for `tp_worker` with `LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS`. No role membership or default/catch-all grants may confer extra access. Role creation belongs to administrator bootstrap; `tp_migrator` must not gain `CREATEROLE` to run a migration.
- Provide an explicit, repeatable bootstrap path for an **existing** database volume and the guarded test bootstrap/CI. Docker init SQL alone runs only on fresh volumes. Do not recreate volumes or migrate the user's development database to exercise this path.
- Wire the worker to its dedicated credential in Compose/settings/test fixtures; keep API on `tp_app` and migrator credentials out of both runtime processes. Retain existing configuration semantics where sufficient; validate the connected role so a worker cannot silently run as `tp_app`, `tp_migrator`, or a superuser. Never print DSNs or secrets.
- Add the next `0008_job01_worker_lifecycle_foundation` revision after `20261209_0007`; align ORM constraints/indexes and `platform/schema_manifest.json` to the actual Alembic head. Do not implement `0009`.
- Expand outbox states to `PENDING | DISPATCHED | CANCELLED` with `cancelled_at`. Expand jobs to `PENDING | LEASED | SUCCEEDED | DEAD_LETTER | CANCELLED | DISCARDED` with `cancelled_at` and `resolved_at`. `resolved_at` records operator discard; replay clears it. Enforce mutually consistent lease/completion/dead-letter/cancellation/resolution fields. Do not blindly copy the spike's `discarded_at` naming into the production schema.
- Add `job_schedules` with unique `schedule_key`, `job_type`, positive `interval_seconds`, `next_run_at`, nullable `last_run_at`, paired `lease_token`/`lease_expires_at`, and `enabled`. Explicitly revoke inherited/default `tp_app` and `PUBLIC` access before granting the worker allowlist.
- Add nullable `trips.previous_status` constrained to `COMPLETED | CANCELLED`, `alert_settings_json JSONB NOT NULL DEFAULT '{}'`, and `ix_trips_lifecycle_due` on `(status, start_at_utc, end_at_utc)` for non-deleted `PLANNING`/`ACTIVE` rows. These are foundation fields; no new lifecycle/settings API or sync payload fields in B0.
- Implement exactly the five named functions in ADR-007 §3.2, owned by `tp_migrator`, with fixed `search_path`, qualified objects, bounded validated arguments, system-context validation, and explicit grants/revokes. SQL lifecycle apply must atomically guard current version/state/elapsed boundary/non-deleted active ownership and emit the existing commit-safe trip sync representation and immutable system audit. Test stale, premature, unsupported and duplicate calls as well as success.
- Preserve both compaction bounds: safe snapshot xmin **and** the minimum live-retention xid. Preserve tombstones and fresh history, including a later-committed backdated row. Operational purge uses existing expiry rules, excludes active/unresolved jobs and audit, respects source-outbox foreign keys, and prunes only bounded eligible rows.
- Follow ADR-007 §3.7 for exact lifecycle metrics through the same discovery function. A capped discovery page must not masquerade as a total; no sixth privileged function or direct domain grant is allowed.
- Document downgrade behavior. Demonstrate two populated `0007 -> 0008 -> 0007` cycles preserving representable domain/queue data and privileges. For B0-only terminal states that cannot be represented safely at `0007`, prove a fail-closed preflight with no partial changes; never reactivate cancelled/discarded work or silently delete it to pass downgrade. Production rollback remains application rollback/forward repair as documented in the runbook.

### 2.2. Stage 2: production primitives and runtime

- Reuse `OutboxWriter`, `OutboxDispatcher`, `JobRunner`, `JobHandlerRegistry`, `WorkerRuntime` and short UoWs. Add production helpers where needed; no production import from `tests/` or `spike_job_01`.
- Cancellation affects prior `PENDING` intents/jobs in the same source-mutation UoW as replacement enqueue. Already-dispatched outbox rows retain their history; cancel their still-pending jobs. Already-`LEASED` work must re-check authoritative generation/state before effects; clearing a queue row alone is insufficient. Default aggregate cancellation (`dedup_prefix=None`) covers all that aggregate's intent kinds and preserves unrelated aggregates.
- Persist generation authority in PostgreSQL, using existing aggregate versions where appropriate. Prove same-generation dedup and `A:gen1 -> B:gen2 -> A:gen3` for lifecycle and reminder intent helpers, including resuming leased gen1 after gen3 is authoritative. Reminder evidence uses a test-owned durable source fixture and simulated effect sink around production queue/helpers, without introducing checklist/booking/reminder business features. No real notification delivery.
- Add a multi-replica-safe periodic scheduler using `job_schedules`, short `SKIP LOCKED` claims, fenced schedule leases and atomic occurrence enqueue/advance. Recovery after outage must enqueue current useful work without an unbounded backlog or duplicate occurrence effects. Keep due/future ordering fair.
- Add supervised automatic heartbeat and bounded renewal timeout. Lost lease, renewal exception, renewal timeout, handler timeout and outer cancellation must cancel **and await/join** owned handler/heartbeat tasks, preserve `CancelledError`, release resources, and prevent post-loss effects. ACK/retry/DLQ/renew remain fenced; heartbeat alone is not an exactly-once guarantee.
- Support graceful `SIGTERM`/`SIGINT` drain: finish at most the active slot; stop claiming runner slots and new scheduler/dispatcher work once stop is observed. Bound shutdown by configured handler limits; join tasks and dispose pools/metrics server. Windows support does not replace real POSIX signal proof.

### 2.3. B0 / B3 ownership boundary

**B0 delivers the five production SQL functions, typed adapters, generic scheduler/runtime and direct integration proofs. B3 owns deployed business orchestration**: lifecycle boundary intent wiring into trip mutations, manual lifecycle/settings APIs, active recurring lifecycle/compaction/tzdb/retention business handlers, and reminder cancellation wiring into those future commands.

Test harness handlers may invoke B0 production SQL functions/adapters to prove all four maintenance operations and outage behavior. Keep such harness glue in tests. Do not register fake successful business handlers in production. Initial business schedule definitions may be present **disabled**, with explicit B3 activation prerequisites; do not enable jobs whose production handlers are absent. Unknown job types still dead-letter fail-closed. Report B0 foundation evidence separately from B3 runtime activation; do not call automatic product lifecycle behavior shipped.

### 2.4. Stage 3: DLQ, telemetry and operations

- Expose `travel-partner-worker dlq list|replay|discard` while preserving the normal worker command. List only sanitized, bounded metadata, never raw payloads or credentials.
- Use a separate explicit operator authorization policy for `worker.job.list`, `worker.job.replay`, and `worker.job.discard`. Ordinary customer scopes do not authorize these actions. Trusted operator identity/allowlist configuration must be provisioned outside untrusted CLI arguments; an arbitrary `--operator-id` or possession of an application account is insufficient. Fail closed when unconfigured or unauthorized. No new public HTTP operator API.
- Replay/discard require bounded, sanitized reason and operator identity. Mutation and immutable audit commit together under the system DB context. Retain canonical replay audit action `worker.job.dead_letter_replayed`; use `worker.job.dead_letter_discarded` for discard. Authorization actions remain `worker.job.replay` / `worker.job.discard`. Prove denial and audit-write failure leave queue state unchanged. Prevent replay/discard of wrong-state jobs and duplicate operator effects.
- Extend existing metrics with `job_dead_letter_count`, `job_leased_active`, `job_scheduled_future`, `trip_lifecycle_overdue_count`, and `trip_lifecycle_transition_lag_seconds`; retain due-only `job_pending`/oldest-due age. Use bounded existing label allowlists; never IDs/PII. Failed polls preserve the last successful snapshot and expose staleness, rather than resetting backlog to zero.
- Add private `/health/live` to `WorkerMetricsServer`, scheduler poll visibility, target-down, persistent DLQ and overdue lifecycle alerts in `infra/observability/grafana/provisioning/alerting/alerts.yml`. Verify restart persistence and relevant PromQL/rule behavior, including idle/future-only queues and failed collection. Preserve loopback-only host exposure; no extra observability topology or paid service.
- Update reliability contracts and monitoring/recovery/operations instructions to describe role bootstrap, SQL privilege boundary, cancellation/discard states, scheduler enablement at B3, drain/fencing, audited CLI examples, metrics/alerts and safe rollback. Clearly distinguish implemented B0 foundation from pending B3 activation.

## 3. Verification, evidence and retirement

Complete [every B0 checklist row](r1-2-b0-acceptance-checklist.md). Create `engineering/r1-2-b0-evidence.md` with the actual baseline/range, environment and schema, exact command/cwd, real `+07:00` execution times, PASS/FAIL/NOT RUN, counts, sanitized artifact references, and cleanup. Separate fresh runs from reused evidence and Windows/local/Linux/remote CI/cloud/native layers.

Use real PostgreSQL 17/PostGIS 3.5 and actual `tp_app`/`tp_worker` connections for privileges and production paths. Test-only source/effect fixtures are permitted for generic primitives; privileged fixture setup or assertions are not runtime proof. Map assertions from **all eight** JOB-01 experiments to production tests, including each negative branch and cancellation fault mode. Counts and similar names are insufficient. Do not reimplement prototype logic inside replacement tests to claim promotion.

Retire `backend/tests/integration/spike_job_01/` only after the map demonstrates complete production replacement and the required checks pass. If any invariant or POSIX proof remains unverified, retain the spike, mark the row and B0 acceptance pending, and report the precise gap. Do not implement B3 merely to justify retirement. Keep Money/Vault prototypes through R1.3.

Suggested final regression commands from `backend/` (use the locked environment, not dependency upgrades):

```powershell
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
.\.venv\Scripts\python.exe -m mypy --platform linux src tests scripts
.\.venv\Scripts\python.exe -m mypy --platform win32 src tests scripts
.\.venv\Scripts\python.exe -m pytest tests -m "not integration" -q
.\.venv\Scripts\python.exe -m pytest tests -m integration -q
.\.venv\Scripts\python.exe scripts/export_openapi.py --check
.\.venv\Scripts\python.exe scripts/check_repo_hygiene.py
```

Linux/CI uses `uv sync --locked` then `uv run --no-sync ...`, including the real POSIX process test in `.github/workflows/backend-ci.yml`'s guarded PostgreSQL job. A Linux typecheck, mocked signal, Windows `SIGBREAK` or `proc.kill()` on Windows is not POSIX `SIGTERM`/`SIGKILL` evidence. Record actual Linux local/CI results and remote run provenance separately; pending CI is not PASS. Validate Compose with `config --quiet` and applicable alert/config checks; do not dump resolved secret configuration. Run generated mobile API drift checking to confirm the unchanged HTTP boundary; full mobile tests/build/device work is only needed if an unexpected mobile/contract impact is identified and brought back into explicit scope.

## 4. Environment, Git and stop conditions

- All implementation artifacts, UI/system text, reports and commits are English. Preserve Unicode user data. Comments explain non-obvious reasoning/invariants only.
- `docs/` and `.local/` remain ignored/local; never force-add, publish, bundle or copy them wholesale. Keep `.vscode/` untouched. Never dump `.env`, tokens, secret DSNs or raw sensitive payloads.
- Before starting services, inspect actual state. Destructive integration work targets **only local `travel_partner_test`**, guarded by `backend/tests/integration/conftest.py`, extended equivalently for worker connections. Record test/dev schema/data baselines, verify development DB untouched afterward, and restore initial service state in `finally`, including on failure. Never recreate volumes or clean/migrate `travel_partner` for test convenience. The handoff's stopped-container/empty-test-DB snapshot is historical, not current permission to erase data.
- No cloud provisioning, deployment, credit spend, real email/notification sends, device/ADB work or SDK/dependency upgrades. Keep native/offline/security/domain contracts and Sync v1/v2 unchanged. No `0009`, Sync v3, mobile SQLCipher migration, execution screens, UX redesign, or irreversible Trip/Account/Vault purge.
- Once this implementation assignment is explicitly given, follow existing verified-stage Conventional Commit/push policy with explicit path staging and reviewed staged diffs. Do not amend/rebase/force-push. Continue after the latest commit using actual client time, never restart the September history, fabricate timestamp gaps or alter evidence times. No commit/push is performed by this planning handover.
- If an unforeseen issue requires broader privileges, a sixth privileged function, a business/API contract change, unsafe data operations or a B1–B6 feature, stop that dependent change and report the concrete decision needed. Continue independent in-scope work. Missing Linux/CI evidence stays unmet; do not weaken criteria or declare B0 complete.
- Final handoff: ordered commit range and status; behavior changes; per-check evidence and eight-experiment assertion map; role/schema/manifest proofs; process/signal evidence; service/data cleanup; residual gates. Stop for independent review. B1 is only the proposed next batch, and DUX-01 may proceed separately.

## 5. Separate UX programme

DUX-00 exists as a brief/source audit. DUX-01 has IA/journey proposals but **no low-fi wireframes, validated prototype, usability evidence or Design-ready artifacts**. R1.1 functional acceptance is not UX-final acceptance. The next design package covers Trips, Trip Overview, Explore/Route Builder, Compare/Finalize, Plan/impact review and Money summary, including offline/conflict states. Design can proceed alongside backend B0; B0 grants no UI implementation scope. Future reviewed English design handoff belongs in `engineering/ux/`; local Vietnamese proposals remain ignored.
