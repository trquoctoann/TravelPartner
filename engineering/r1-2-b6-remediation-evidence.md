# R1.2-B6 remediation execution ledger

2026-12-17, Asia/Bangkok. **IN PROGRESS — NOT ACCEPTED.** This continues [the executable assignment](r1-2-b6-remediation-prompt.md) and [ADR-009](adr/009-process-local-draft-continuity.md). Original [evidence](r1-2-b6-evidence.md), manifests, failed/rerun receipts and independent dispositions remain historical and unmodified. Independent acceptance remains with the original Architect/Reviewer.

## Entry and ownership, before implementation

Actual entry HEAD `18580e72c207b3665ba459deeaa5b46ea6d690ce`, unchanged Architect documentation following reviewed submission `bd6c70eb774c3b704af85d6c6516ace7bf6261f6`. App source `625a56f8ed4601a3de04c344375fbe0e6a565fa3`. Index empty; only user `.vscode/` untracked. Ancestor/tree AGENTS search found none. Editor settings SHA256 `4c877983b7fe645c5c8bc37cca10c11598f5fe06f9d6e6ce45a1b06261909e3c`. Remote main is still `bd6c70e`; preserve the Architect commit without rewriting history. New receipts use `.local/b6-adr009-20261217/`; previous receipt directories/manifests are not overwritten. No ignored Vietnamese `docs/` or `.local/` is staged/published.

Owner gave a fresh test-window approval in this continuation. Live discovery, not an old endpoint, found one USB Android device, Redmi23090RA98G. Current device/settings/app-data inventory precedes installation or disruption. Test only this designated connected device; restore initial settings and remove only newly owned resources. TalkBack remains declined; do not request it again. Familiar-owner evidence is separate from missing novice/hardware-keyboard evidence.

## Declared ADR-009 transport design and bounds

These are implementation constraints declared before source edits; they are not verified results. The first integration is a checklist draft in the actual product. Expand to the inventory only after a physical acknowledged Hermes-reload proof succeeds.

- Process-owned Kotlin holder, independent of ReactContext/module/Activity instances, with a random process identity and runtime lease. One-use transfer; no disk, Bundle, saved state, SecureStore, intent, URL or clipboard draft persistence.
- Schema1: current account/session epoch, security generation, monotonically ordered capture generation, explicit semantic entry keys/revisions, editing values and permitted editor/field/scroll context. No token/password/OTP/key/raw document/React state/preview object/validation receipt enters the transport.
- Maximum combined transfer8MiB UTF-8;128 draft entries;1MiB per entry;1024 registered inputs;256KiB per input. No truncation. An exceeded bound leaves the existing editing runtime intact and exposes a deferred update/retry. Tests must check valid product input limits and the explicit overflow path.
- Capture deadline5000ms, measured by Android elapsed realtime. A font request coalesces/supersedes predictably. Native reads the latest registered visible input text/selection/composition; JS reconciles delivered native edits, reaches a known local-action/commit boundary and acknowledges a schema-validated snapshot. Native rechecks generation and input equality on the UI thread before sealing and reloading. Changed input supersedes/retries within the deadline. A mere effect mirror is never sufficient.
- An active local Save must finish committed/rolled back before capture ACK. No timeout forces reload. Exact submitted generation is cleared before transfer; no automatic submission/replay. A failed Save retains editable intent. Action entry is fenced during the capture barrier.
- New Hermes completes existing fail-closed bootstrap, lawful account/session and current scope checks before hydration/reveal. Lawful offline unlock remains supported. Retain temporary-lock drafts privately until same-account unlock. Received revoke/switch/logout/wipe/scope revoke invalidate native and JS generations before content returns; stale callbacks cannot recreate them.
- Controlled detach preserves only an acknowledged native transfer; normal provider teardown keeps existing cleanup. Consume/drop the transfer after hydration. Save/Cancel/ordinary Back clear the correct semantic entry in both tiers. Scope purge retains unrelated lawful drafts.
- Restore the intended existing editor and permissible focus/selection/scroll; never put editing values into navigation parameters. Re-read current saved source and regenerate previews/validation. Source-bound consent and recovery confirmation are renewed, not transported as authority.

## Form/field inventory to implement after narrow proof

| Family / existing ownership | Editing intent included | Excluded or regenerated |
| --- | --- | --- |
| Checklist `b53:trip:record:checklist:*` | New/edit identity, title, DATE_ONLY due date, phase and explicit linked record IDs; input selection/context | Saved rows, review/preview, busy/error state |
| Ordinary activity `activity:trip:*` | Chosen visit/day/transfer side/DayTrip, place/rest kind, title/time/duration/notes and editable source fields | Current plan/record authority, validation/preview/hash/consent |
| Private place `private-place:trip:*` | Search text, manual name/city/country/category/coordinates/notes, selected user intent | Provider results, duplicate authority/confirmation, current saved caches |
| Booking/lodging `b53:trip:record:*` | User-entered interval/zone/duration/price/currency/FX input, private reference, link/occupancy/segment fields | Saved record/basis snapshot, computed interval authority, review/confirmation |
| Settings `b53:trip:settings:*` | Five Yellow toggles, two ranges and proposed-default editing intent | Submission receipts, pending intent authority, review |
| Delay/disruption/transport `b53:trip:*` | Numeric/time/location/transport/cost editing intent and explicit choices as user input | Preview, source-bound approval/DST/recovery/detach/keep confirmations; regenerate against current source |
| Tour/Needs Review/lifecycle/boundaries/recovery | Applicable typed fields, source record/operation identity and editing intent | Provider action, review objects, confirmation/acknowledgement and stale decisions |
| Create/detail trip | Title, destination, currency/travelers/zone/notes; explicit dirty fields | Account/profile/saved trip, errors, mutation state |
| Explore/create/edit candidate route | Visible route-input fields, stop/transit estimates, boundaries, travelers and explicit day contexts | Saved route object, compare/adoption authority, budget preview |
| Planning tools/materialization/wishlist | Typed structure/day/date/estimate/hours inputs and current editor context | Materialization/structure preview/token/hash, authoritative saved arrays, consent |
| Shared navigation context | Current authorized editor identity, selected day/pair/visit, permitted scroll/focus/selection | Arbitrary navigation/React state or private values in URLs |
| Authentication and diagnostic screens | No credentials or protected diagnostic payload | Passwords, OTPs, auth/recovery tokens, keys and raw documents are always excluded |

## Validation map

Track C01–C17 and all36 original rows in the execution matrix. C01 entry is observed; C02–C17 remain unverified. Required sequence: narrow real reload → all-family/security/action integration → final host checks/both APKs → Today offline10warm/5cold plus online → remaining native J01–J08/clock/privacy/layout → restoration/focused publication/exact-HEAD CI. Unaffected backend/PG/soak receipts may be reused only with exact source and an explicit reason. No readiness or acceptance is inferred from this ledger.

## Narrow implementation / host receipts before native proof

The first transport policy admits checklist editing fields only; any registered unsupported RAM entry or uncovered protected native input defers reload rather than dropping it. Later inventory integration remains required. Native diagnostics expose counts/status only. The test observer now supports content-redacted IDs/bounds/digests, native input-digest assertions and bounded rapid native edits immediately followed by a real system font change. New draft-continuity receipts must use that redaction; no actual draft text is written to logs/manifests/diagnostics.

The UI-thread acknowledgement seals only unchanged latest native input. It briefly blocks further delivery to the old native fields while replacing that acknowledged runtime, closing the ACK→teardown input gap; capture failure restores the current fields. The transferred byte copy is erased only after schema validation and lawful JS hydration are acknowledged. Runtime leases and monotonic generations fence late cleanup/status/capture callbacks. Generic managed string copies are not claimed perfectly zeroized.

Host results so far: B53/B54 plus the initial holder regressions **3 suites/100 tests PASS,112.218s**; updated lifetime/schema/anonymous-bootstrap and native wiring guards **2 suites/13 tests PASS,2.653s**. The seam actually replaces the JS modules/store while retaining an independent process-holder model; it is not a native proof. First holder run8/9 exposed a stale-cleanup lease exception, retained and repaired without promoting an old callback to a new lease. First type run caught a nullable account binding; subsequent type checks pass. New native compilation/install/reload has not yet run. Original assertions/guards remain unchanged.

Fresh native environment plan: uniquely labeled `tp-b6-adr009-20261217-*` resources, verified free loopback PG55437/API8000/auth8001/proxy8002, database `travelpartner_b6_adr009_20261217_test`, current migration head and original least-privilege app/migrator/worker roles. Supported current-v3 API/UI only; simulated auth labeled. Validate the actual target and resource ownership before creation/migration/cleanup. Old database resources and closed test windows are not reused.

First native build on narrow source219060d failed safely during prebuild: Expo executed the draft Activity mod before the security Activity mod, so the required accepted font hook was not present yet. The guard refused replacement. Compose the existing idempotent security helper before wrapping its hook; retain its later plugin execution and security assertions. Add the raw-Activity/reverse-order regression, preserve this failed build and use a fresh output directory for rerun. No APK/install/reload result is inferred from prebuild.

Before the first physical proof, inspection of build 02 found that the default Activity configuration mask omitted fontScale. The draft plugin now opts the existing Activity into fontScale configuration delivery so the acknowledged barrier runs against the live editor before the accepted Hermes reload. Existing configuration flags and the metrics/security hook are retained. Four native wiring guards pass (narrow-plugin-rerun-02.log); physical proof is still pending.

Narrow physical attempt 03 on source82b071a / standalone SHA256 b574a253ca9824780db49490e7fd84ceef57bed516ffce76ae30c6a51c79f4ff: observer delivered24 native edits immediately before real font1→1.45. Android PID11324 remained; product diagnostics matched runtime attachments2 / acknowledged handoffs1 / lawful hydrations1 / IDLE. Reopening the authorized checklist editor matched the latest input digest (selection31/31). This proves retained latest text across an actual replaced Hermes lifetime, but the editor did not reopen automatically: it initially displayed the Activity's original sign-in route. That context failure and the unsupported observer focus/incorrect destination-selector attempts are retained. Add semantic editor restoration and bounded native layout/focus/scroll restoration before expanding families. No protected input values were logged. Fresh bootstrap01 also failed during PostgreSQL initialization; bootstrap02/current migration succeeded without resetting a queue or shared database.

The context patch adds strict editor identity/parameter allowlisting and one-use restoration after lawful bootstrap. Eighteen holder/native-wiring tests pass (narrow-guards-02.log), including delayed claim after purge, concurrent bootstrap and private route-parameter exclusion. Type check narrow-types-07 passes. Physical context/focus/repeated-font validation remains pending.

Narrow build04 failed Kotlin compilation before producing an APK: the ancestor walker inferred both View and ViewParent parent properties. Resolve that overload explicitly as View, retain the compiler failure and rebuild in a fresh directory. No device result is attributed to build04.
