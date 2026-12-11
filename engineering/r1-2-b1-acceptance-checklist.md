# R1.2-B1 — Independent Acceptance Checklist

Prepared 2026-12-11 against `05c6435`. B0 is [accepted locally](r1-2-b0-review-2026-12-11.md). This is the checklist for the [bounded B1 assignment](r1-2-b1-implementation-prompt.md). **B1 IMPLEMENTATION DELIVERED — INDEPENDENT REVIEW PENDING** at `f0f1bd4`; see the [implementer's evidence](r1-2-b1-evidence.md). Delivery is not acceptance: all rows remain pending until independent review. This documentation cleanup performs no B1 code review.

| ID | Required evidence | State |
| --- | --- | --- |
| B1-SCOPE-01 | Actual starting HEAD/worktree/newer changes recorded; pre-existing acceptance/UX files preserved. Only pure domain, mirrors, conformance/tests and B1 documentation change. No API/schema/sync/storage/UI/runtime activation. | PENDING |
| B1-DOM-01 | Typed immutable internal contract covers item identity/scope/kinds/fixities/time basis, source revisions, warning settings, supplied availability/travel/locations/prices and explicit unknowns; no I/O or ambient time/zone. Versioned deterministic output/error ordering. | PENDING |
| B1-CON-01 | Closed hours/holiday, whole-visit containment, overlap/travel gap and HardBooking/check-in buffer Red findings; trip-only overrides; Red never dismissed; boundary equality/midnight cases. | PENDING |
| B1-CON-02 | Peak, travel/backtracking, density and meal Yellow findings; valid threshold bounds/defaults; per-kind disable/per-finding dismissal; materially changed inputs re-evaluate; free/rest and meal-included tour semantics. | PENDING |
| B1-RIP-01 | AC-06.1 exact golden; only scoped eligible FLEXIBLE work shifts; PINNED/HARD_BOOKING/FIXED_INSTANT and completed/past/unrelated work unchanged. Explicit shorten/skip/NeedsReview/Backup effects; Red remains visible after KEEP_NEEDS_REVIEW. | PENDING |
| B1-DIS-01 | Four explicit disruption triggers; feasible Must-go priority; protected records preserved; explicit shorten/skip/defer/swap; day-trip context, current-location/fallback/no-anchor and missing-data cases; no provider/optimizer/vendor action. | PENDING |
| B1-TRN-01 | AC-06.2 exact +25m/-130,000/-330,000 and explicit 10-minute lateness; unknown price not zero; exact minor-unit/FX handling; flexible combined preview; booked-transit detachment confirmation and unchanged protected booking. | PENDING |
| B1-PRE-01 | execution-rules/v1, complete canonical input hash and current source revisions; stale/foreign/tampered preview or invalid decisions rejected with zero partial/input mutation. Deterministic repeat/no-op semantics. | PENDING |
| B1-TIME-01 | TIME-01 reuse, both gap/fold resolution paths, UTC ordering/equality, date-line/midnight and device-zone invariance; no fabricated UTC for RELATIVE_DAY or implicit shift of fixed instants. | PENDING |
| B1-STATE-01 | computeEffectiveTripStateTs matches existing Python oracle, start/end equality and ACTIVE/COMPLETED non-regression; explicit supplied now; no anchor persistence/native bridge or lifecycle mutation. | PENDING |
| B1-BOUND-01 | Malformed enum/threshold/time/duration, duplicate IDs, foreign scope, invalid source revisions and 0/1/1,000/1,001-item inputs have explicit matching outcomes without truncation. | PENDING |
| B1-PAR-01 | execution-v1.json explicit independent expected outputs/errors cover every assignment category. Both runtimes evaluate every vector and reject missing/unknown/skipped cases. Exact values, stable ordering and hash parity. | PENDING |
| B1-PROP-01 | >=500 seeded nontrivial scenarios across Ripple and Disruption; reported seed/distribution/coverage; protected full records and IDs, input immutability, unrelated scope and retained Red findings asserted. | PENDING |
| B1-ARCH-01 | Python AST and TS dependency boundaries pass; pure mirrors have no React/UI, network, DB/storage or Node dependency. Existing pure helper reuse is acyclic. | PENDING |
| B1-REG-01 | Ruff lint/format, strict Linux/Windows mypy, full fast backend, TS typecheck, full Jest, shared conformance/property tests and Android Hermes bundle pass with actual counts/commands. | PENDING |
| B1-REG-02 | OpenAPI/generated API types no drift; manifest remains 0008; existing temporal/route/money/worker/font-layout behavior retained. Fresh vs reused DB/container/native checks justified by actual diff. | PENDING |
| B1-HAND-01 | English domain contract and evidence map every row to source/tests; exact commit/CI provenance and failure/reuse limits; hygiene and explicit stage paths clean; no owner/UX/local-doc changes staged. No self-acceptance/B2 start. | PENDING |

Acceptance authority: independent Architect/Reviewer. Every row requires concrete evidence. B0 acceptance and DUX-01 acceptance remain closed; DUX-02 continues separately. No application redesign or later-batch assignment is implied by this checklist.
