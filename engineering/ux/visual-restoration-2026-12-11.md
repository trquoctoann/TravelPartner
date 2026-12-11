# DUX-01 — Exact Pre-Warm Presentation Restoration

> Final decision: [DUX-01 accepted and complete](dux-01-acceptance.md). The original presentation is the frozen baseline; both experimental refinements were not selected. Current product UI matches this baseline; only the external preview-status caption records acceptance. The byte values below describe the preserved original snapshots.


Recorded 2026-12-11, Asia/Bangkok.

**Owner decision: reject Warm Journeys and restore the preceding interface exactly.** The active design is again Monochrome Journeys, revision 3, as displayed before the Warm presentation. Core-flow approval remains valid. This task does not introduce a replacement style or retain selected pieces of the rejected proposal.

## Restoration method and proof

Recover the original screen JavaScript, base CSS and shell directly from the preserved pre-Warm conversation fragment. Replace embedded asset data with the same build placeholders and remove the Warm stylesheet from the active builder. Rebuild both views and compare bytes against the preserved revision-3 views.

| Active view | Result | SHA-256 |
| --- | --- | --- |
| Canonical Wireframes | Exact match, 219,997 bytes | `c788098a012a53601c0456bc6fe6a2cf139647df3a38540a4f8042d298a09f81` |
| Concept | Exact match, 219,998 bytes | `b6b72d2ab2d6d9949c1bcb6f26c7374713e515e0efd3eab8afd3d8a9065f60e4` |

The canonical source is [prototypes/dux-01-review.fragment.html](prototypes/dux-01-review.fragment.html). The preserved pre-Warm views are the conversation's `travelpartner-dux01-flow-review.html` and `travelpartner-dux01-flow-wireframes.html`; neither was overwritten. Source reconstruction is verified by the complete rendered-fragment equality, including the original markup, styles and interaction script. The historical caption is also restored verbatim; the separate owner acceptance record is the current authority for flow approval.

The fresh state harness passes **143 assertions / 38 screen renderers**. Warm-only semantic checks were removed from the active harness. The rejected CSS, color checker and specification were initially kept as historical studies, then removed during the owner's post-acceptance cleanup. They were never loaded by the restored builder. Prior Warm contrast figures are not evidence for the selected presentation.

## Current boundary

The original concern about first-use button discoverability remains recorded as feedback. It does not justify keeping parts of the rejected design in this exact restoration. Do not reapply Warm Journeys without a new owner request. Overall visual/native/accessibility/Design-ready gates remain separate from the accepted core flow.

No application code, native asset/configuration, API, DB, service or Git history changed. No commits or pushes. R1.1 acceptance/deferrals and independent B0 review remain intact; `.vscode/` is preserved and ignored Vietnamese working documents remain unpublished.
