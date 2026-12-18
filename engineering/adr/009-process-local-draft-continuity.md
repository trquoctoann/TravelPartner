# ADR-009 — Process-local draft continuity during Android font reload

> **Bounded implementation exception — 2026-12-18:** The [Architect SDK decision](../r1-2-b6-sdk-lifetime-decision-2026-12-18.md) now authorizes exactly the two locked-version vendor lifetime guards and reproducible native build integration after demonstrated renderer failures. All RAM-only, lawful hydration, security/Save/Cancel/purge and physical-validation requirements below remain. No SDK version upgrade or B6 acceptance is granted. See the [current review](../r1-2-b6-remediation-review-2026-12-18.md).

| Attribute | Decision |
| --- | --- |
| Date | 2026-12-17, Asia/Bangkok |
| Status | **Accepted for bounded implementation; implementation and physical verification pending** |
| Authority | Technical Architect, following independent review of the blocked R1.2-B6 checkpoint at `bd6c70e` |
| Scope | Account-scoped unsaved product form drafts across the existing same-process Android font-triggered Hermes reload |
| Related authority | [ADR-006](006-offline-security-and-private-vault-storage.md), [B4 runtime contract](../r1-2-b4-mobile-runtime-contract.md), [B6 review](../r1-2-b6-review-2026-12-17.md) |

## Problem

The accepted RN 0.76 Fabric workaround refreshes Android display metrics and reloads ReactHost on a native font-scale change. The production B6 device run on source `222d439` demonstrated loss of an unsaved checklist title; the relevant native plugin and JS RAM store remain unchanged in source `625a56f`. `accountDraftStore.ts` lives inside Hermes and cannot survive destruction of that runtime. Provider teardown also clears its JS buckets. Re-entering the text after reload proves rendering only, not continuity.

Drafts must remain transient and account scoped. Removing the reload without physical proof would restore stale text-measurement defects. Persisting drafts would change their lifetime and security contract.

## Decision

Implement a small **process-local native RAM checkpoint**, integrated with the existing account draft abstraction and controlled font reload. The checkpoint must outlive a ReactContext/Activity instance while remaining inside the same Android application process. Use an ordinary process-owned native component; module-instance fields alone do not satisfy this requirement. No dependency or SDK upgrade is authorized.

The native holder is a transport for unsaved editing intent, not a database, sync queue, authentication authority or cached permission. A restored draft never constitutes a saved operation, ACK, current preview, renewed conflict consent or permission to apply a stale proposal.

## Required lifecycle

1. Inventory existing draft families and navigation identity. Reuse their semantic account/trip/entity/operation keys and explicit Save/Cancel rules. Register ordinary activity, private-place, booking/lodging, checklist, settings and execution/recovery form data where continuity is currently promised. Include applicable create/detail/planning forms rather than silently omitting local component state. Maintain a published inventory of included and excluded fields. Passwords, OTPs, access/refresh tokens, keys, raw documents and arbitrary React state are forbidden checkpoint payloads.
2. Coordinate the existing font-change hook with draft capture. Capture the latest native-delivered edit, including rapid typing and relevant selection/composition state; an effect-only mirror or an unacknowledged asynchronous write before reload is insufficient. A proactive mirror plus an acknowledged capture barrier is acceptable. Declare concrete payload/entry bounds, schema version, generation ordering and a bounded timeout before implementation; preserve valid promised inputs. On capture failure, retain the current editing runtime/proposal and expose a safe retry/deferred reload state. Do not force a destructive reload after timeout, truncate silently or call an old checkpoint current.
3. Reload only after the checkpoint is acknowledged and any active local Save reaches a known committed/rolled-back boundary. Preserve existing atomic SQLite/queue behavior. Reload must neither interrupt a commit into an unknown state nor restore a successfully submitted generation as another actionable Save. Do not add automatic submission or replay. The durable queue remains its own authority.
4. Bind a one-use handoff to the application process, account, session/security epoch and checkpoint generation. Repeated font changes must coalesce or supersede predictably; stale callbacks cannot overwrite a newer checkpoint or recreate a cleared scope. Distinguish controlled reload detachment from explicit security/user purge. Do not globally disable provider cleanup to preserve data.
5. On the new runtime, complete the existing fail-closed bootstrap and lawful account/session/scope validation before revealing or consuming protected drafts. Existing lawful offline authentication/unlock remains supported; an unconditional network requirement is not added. Expired or mismatched account/session/scope generations must not hydrate. Temporary same-account lock may retain RAM privately until lawful unlock. A received revocation, account switch, logout, explicit local wipe or revoked trip scope invalidates the matching native and JS state, including in-flight handoffs, before protected content can return.
6. Restore the intended editor/context and permitted text/selection/focus/scroll without fabricating a user navigation or leaking private content into a URL. Re-read current saved source and regenerate validation/preview. Current source changes still invalidate source-bound decisions. Preserve B54-F1's distinction between a committed/pending intent and an editable unsaved draft.
7. Consume/drop the transfer copy after successful hydration. Explicit Save/Cancel clears the correct draft generation in both tiers; clearing one trip must not erase unrelated lawful drafts. Remove references and overwrite mutable byte buffers where feasible; do not promise perfect zeroization of managed string copies. Stale runtime callbacks must remain fenced after invalidation.

## Storage and security boundary

- **RAM only:** no SQLite/SQLCipher row, file/cache, SharedPreferences/DataStore, SecureStore/Keystore, saved-instance Bundle/SavedStateHandle, clipboard, intent payload or URL persistence. Existing durable saved/queued work is unchanged.
- Process death, force-stop and reboot discard unsaved RAM drafts. This ADR creates no durability promise for unsaved input across those events. Existing encrypted saved work/queue durability still applies.
- No draft values in diagnostics, logs, screenshots or manifests. Diagnostics may report bounded counts/generations and sanitized outcomes. Preserve FLAG_SECURE, backup/extraction/network restrictions and native key behavior.
- No new server contract, migration, domain state, clock authority or permission shortcut. Do not retain/reuse preview objects or decision receipts as current authority.

## Alternatives and limits

Encrypted persistent draft storage is not selected: it changes retention and recovery semantics and requires a separate explicit contract. Removing ReactHost reload is not selected without actual RN 0.76 Fabric raster/cache proof. Font caps, forced field remounts or reopening an empty form do not satisfy continuity.

If an acknowledged same-process checkpoint cannot be made reliable within the locked native architecture, return a narrow failing proof and a concrete alternative for Architect review. That is an engineering dependency, not permission to ship silent loss or invent durable storage. This ADR approves the bounded approach; it does not certify the implementation or close B6.

## Acceptance

Use the [B6 continuation prompt and checklist](../r1-2-b6-remediation-prompt.md). Require real production native font reloads, rapid edits, repeated changes, temporary lock, purge/switch/revocation races, Save/Cancel and busy commit outcomes. Host tests and a native holder unit test alone cannot prove Hermes lifetime continuity. Rebuild both product APKs after native changes, bind receipts to final source/hash, and retest affected security/bootstrap/offline/durability behavior. Frozen Monochrome Journeys revision 3 layout/palette remains unchanged.
