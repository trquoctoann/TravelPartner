# R1.2-B5.1 — Monochrome Journeys First Native Presentation Slice Mapping

- **Batch**: `R1.2-B5.1` (bounded first native presentation slice; does not cover `B5.2`–`B5.4` or `B6`).
- **Entry baseline**: `941568808b18fafedc2821b38189eaa93aeaadbc` (`R1.2-B4` accepted locally per `engineering/r1-2-b4-final-review-2026-12-15.md`).
- **Design baseline**: **Monochrome Journeys revision 3**, applying accepted `DUX-02` foundations and `DUX-04` interaction corrections.

## 1. Governing Design & Engineering Sources

Tracked repository sources used for `R1.2-B5.1`:

- [DUX-01 Acceptance](ux/dux-01-acceptance.md) and [Monochrome Journeys Base CSS](ux/prototypes/dux-01-base.css)
- [DUX-02 Foundations](ux/dux-02-foundations.md), [DUX-02 Tokens JSON](ux/dux-02-tokens.json), and [DUX-02 Android Proof](ux/proofs/Dux02AndroidProof.tsx)
- [DUX-03 Screen Specs](ux/dux-03-screen-specs.md) and [DUX-03 State and Release Matrix](ux/dux-03-state-and-release-matrix.md)
- [DUX-04 Interaction Refinements](ux/dux-04-interaction-refinements.md) and [DUX-04 Android Proof](ux/proofs/Dux04AndroidProof.tsx)
- [DUX-05 Implementation Handoff](ux/dux-05-implementation-handoff.md) and [DUX-05 Screen Mapping](ux/dux-05-screen-mapping.json)
- [Wayfold Brand Package README](ux/brand/README.md) and [Wayfold Canonical 1024px PNG](ux/brand/travelpartner-wayfold-app-icon-1024.png)
- [R1.2 Execute Solo Implementation Plan](r1-2-execute-solo-implementation-plan.md)

Local assignment inputs (untracked working records kept out of Git):
`engineering/r1-2-b5-1-implementation-prompt.md`, `engineering/r1-2-b5-1-acceptance-checklist.md`, and `engineering/r1-2-b4-final-review-2026-12-15.md`.

## 2. Canonical Brand Asset Provenance

- **Canonical source**: [travelpartner-wayfold-app-icon-1024.png](ux/brand/travelpartner-wayfold-app-icon-1024.png)
  - SHA-256: `34C5BAF0CEC3C7EC87DC7AB96E55B1BC95321D1CF01DCFD4CCF8FD6554DFBFD9`
  - Dimensions: `1024 x 1024` PNG
- **Bounded production header raster**: `apps/mobile/assets/brand/wayfold-mark-96.png`
  - SHA-256: `94B951027FCD6D702C370AC1C3A66AC5914C1AF8C8ACD978A14A07CE7E2FF753`
  - Dimensions / size: `96 x 96` PNG (`3,157` bytes), downscaled deterministically using bicubic interpolation (`HighQualityBicubic`) without redrawing or adding runtime SVG/font dependencies.
- **Usage**: Rendered inside `WayfoldBrandHeader` at `28 x 28 dp` alongside `"TravelPartner"`. Restrained apricot (`#FB9441`) remains confined to the canonical Wayfold mark facet and is never used as a screen accent, button fill, or status color.
- **Deferred native asset work**: Android launcher icon / `app.json` native asset changes remain explicitly outside `R1.2-B5.1`.

## 3. Resolved Semantic Token & Theme Mapping

Single source of truth: `apps/mobile/src/shared/ui/tokens.ts` feeding `apps/mobile/src/shared/ui/theme.ts` (`MD3LightTheme`; native dark mode is NOT activated in `B5.1`).

| DUX-02 Role | Token Key (`tokens.ts`) | Resolved Light Hex | Notes / Audited Constraint |
| --- | --- | --- | --- |
| Primary paper canvas | `colors.background`, `colors.surface` | `#FFFFFF` | Light monochrome editorial base |
| Soft muted surface | `colors.surfaceMuted`, `colors.secondaryBg` | `#F5F5F3` | Input fields, secondary action fills, neutral cover surfaces |
| Primary ink | `colors.textPrimary`, `colors.primaryPressed` | `#202120` | 16.156:1 on `#FFFFFF`; 14.8:1 on `#F5F5F3` |
| Quiet text & essential border | `colors.textSecondary`, `colors.controlBorder`, `colors.border` | `#6E706E` | 4.993:1 on `#FFFFFF`; 4.574:1 on `#F5F5F3` (resolves `DUX02-A02`) |
| Decorative divider / hairline | `colors.line`, `colors.secondaryPressed` | `#E9E9E5` | Decorative separators and pressed secondary fill only; never essential field border |
| Primary action fill / ink | `colors.primary` / `colors.onPrimary` | `#282A28` / `#FFFFFF` | 14.462:1; opaque busy state retains full contrast (zero opacity fade) |
| Warning / Amber | `colors.warningBg` / `colors.warningBorder` / `colors.warningText` | `#FFF0E2` / `#B95209` / `#202120` | Resolves `DUX02-A01`: warning text uses `#202120` ink (14.475:1), icon/border uses `#B95209` (4.402:1 >= 3:1) |
| Error / Red | `colors.errorBg` / `colors.errorBorder` / `colors.errorText` | `#FDF2F2` / `#A63830` / `#A63830` | 6.502:1 on `#FFFFFF`; >= 5.9:1 on `#FDF2F2` |
| Informational / Offline Blue | `colors.infoBg` / `colors.infoBorder` / `colors.infoText` | `#EDF3F6` / `#426277` / `#426277` | 5.779:1 on `#EDF3F6` |
| Calm Success / Synced | `colors.successBg` / `colors.successBorder` / `colors.successText` | `#EFF4F0` / `#3B624B` / `#2E523D` | Harmonized low-saturation sage passing WCAG AA (>= 6.2:1) |
| Bottom navigation bar | `colors.navBg` / `colors.navText` / `colors.navChip` / `colors.navSelected` | `#2B2D2B` / `#CBCECA` / `#444744` / `#FFFFFF` | 8.738:1 unselected; 9.415:1 selected |
| Brand reference | `brand.charcoal` / `brand.white` / `brand.apricot` | `#1C1C1C` / `#FFFFFF` / `#FB9441` | Canonical Wayfold mark palette only |

Typography retains the native Android `sans-serif` / platform system font contract (`allowFontScaling={true}`, `maxFontSizeMultiplier={2}`, `textBreakStrategy="simple"`, zero fixed `lineHeight`, zero remote/bundled web fonts).

## 4. Production Route & Screen Inventory (`R1.2-B5.1`)

### Global Navigation Shell (One bar at a time: `Trips` / `Saved` / `Profile`)

| Route | Component | B5.1 Role & Runtime Data Source |
| --- | --- | --- |
| `/` (`app/index.tsx`), `/trips` (`app/trips/index.tsx`) | `TripsListScreen` | Wayfold header, `"Your next chapter."`, real `runtime.trips` cards with phase/status badge and `SyncStatusBadge`, offline/reauth/upgrade/conflict banners, actionable `Sync now`, quiet `SyncStatusLine`, `GlobalNavigationBar` (`Trips` active). |
| `/saved` (`app/saved.tsx`) | `GlobalSavedScreen` | Truthful unavailable explanation for standalone cross-trip personal Saved collections plus working choose-trip -> `/trips/[tripId]/wishlist` continuation backed by `runtime.trips` (zero invented empty personal collection). `GlobalNavigationBar` (`Saved` active). |
| `/profile` (`app/profile.tsx`) | `ProfileScreen` | Read-only signed-in account summary (`runtime.accountProfile`), direct rows to `/account/sessions` (`Account & Devices`), `/more/sync` (`Offline & sync`), and `/diagnostics` (`Foundation Diagnostics`). Zero fabricated preference editors. `GlobalNavigationBar` (`Profile` active). |
| `/more/sync` (`app/more/sync.tsx`) | `SyncDetailsScreen` | Global truthful Offline & Sync details reading `runtime.loadAllPendingChanges()`, `runtime.conflicts`, `runtime.protocolState`, `runtime.authSyncState`, `runtime.isOffline`, `runtime.lastSyncedAt`. Lists all queued operations with exact FIFO/barrier status; links supported R1.0/R1.1 conflicts to `/trips/conflict/[operationId]` and explicitly guards Sync v3 conflicts from misrouting into R1.1 screens. |

### Trip Creation, Overview, Details & B5.1 Read-Only Trip Destinations (`Overview` / `Plan` / `Places` / `Money` / `More`)

| Route | Component | B5.1 Role & Runtime Data Source |
| --- | --- | --- |
| `/trips/create` (`app/trips/create.tsx`) | `CreateTripScreen` | Local-first trip creation with single-flight submit guard, account-scoped RAM draft survival across lock/reflow, zero-write Cancel, and `router.replace("/trips/[tripId]")` opening the new trip Overview so Back never resubmits. |
| `/trips/[tripId]` (`app/trips/[tripId]/index.tsx`) | `TripOverviewScreen` | Real chosen candidate route lookup strictly via `plan.data.source_candidate_route_id` (never anchor/first fallback; explicit notice if unavailable); stored vs B4 effective trip state via `evaluateTripEffectiveStateLocalFirst` (showing provenance/unanchored state); trip facts; BigInt budget summary; distinct open Needs Review vs Sync Conflict counts; phase-appropriate navigation CTA (zero lifecycle writes; `ARCHIVED` never offers "Resume travel"); link to Details (`/trips/[tripId]/details`); quiet `SyncStatusLine`; `TripNavigationBar` (`Overview` active). |
| `/trips/[tripId]/details` (`app/trips/[tripId]/details.tsx`) | `TripDetailScreen` | Preserved real metadata editor (title, destination, currency, travelers, notes, active-trip delete guard, stale-remote banner, dirty-field preservation, lock-safe account-scoped draft). Returns cleanly to Trip Overview. |
| `/trips/[tripId]/today` (`app/trips/[tripId]/today.tsx`) | `TripTodayScreen` | Strictly read-only Today view powered by B4 `loadTripTodayLocalFirst`. Displays `V3_BOOTSTRAP_REQUIRED`, `UNANCHORED_OFFLINE`, `READY`, timezone dividers, `FIXED_INSTANT` / `LOCAL_WALL_CLOCK` / `RELATIVE_DAY` items, and protected bookings with zero mutation controls. `TripNavigationBar` (`Plan` context). |
| `/trips/[tripId]/money` (`app/trips/[tripId]/money.tsx`) | `TripMoneyScreen` | Strictly read-only Money view powered by `loadTripBudget` using exact BigInt formatting (`safeFormatMinor`). Shows immutable Initial Target Baseline (`SET` vs `UNSET`, no synthetic percentage variance when unset), Current Forecast, and explicit R1.3 boundary note for actual expenses/refunds. `TripNavigationBar` (`Money` active). |
| `/trips/[tripId]/more` (`app/trips/[tripId]/more/index.tsx`) | `TripMoreScreen` | Trip-scoped utilities linking strictly to real implemented destinations: Trip Details & Metadata, Offline & Sync Details (`/trips/[tripId]/more/sync`), Today (Read-only), Explore Candidate Routes, Account & Devices, and Foundation Diagnostics. Zero dead Vault/Archive/Delete/Export/Reminder controls. `TripNavigationBar` (`More` active). |
| `/trips/[tripId]/more/sync` (`app/trips/[tripId]/more/sync.tsx`) | `SyncDetailsScreen` | Trip-scoped truthful Offline & Sync details backed by `loadTripPendingChanges(tripId)` and trip-filtered `conflicts`. `TripNavigationBar` (`More` active). |

### Preserved Existing R1.0 / R1.1 & Auth Routes (Unbroken Continuations & Deep Links)

All existing routes remain registered, guarded by `ProtectedRouteGate` where required, and inherit the migrated monochrome theme tokens automatically:

- Auth / Lock: `/sign-in`, `/sign-up`, `/recover-password`, `/reset-password`, `/auth/callback`, `/locked-reauth`
- Account & Diagnostics: `/account/sessions`, `/diagnostics`, `/shell`
- Existing Trip Planning Continuations:
  - `/trips/[tripId]/explore` (`ExploreRoutesScreen`), `/trips/[tripId]/explore/[routeId]` (`RouteEditorScreen`), `/trips/[tripId]/explore/compare` (`RouteCompareScreen`)
  - `/trips/[tripId]/plan` (`TripPlanScreen`), `/trips/[tripId]/plan/structure-preview` (`StructurePreviewScreen`), `/trips/[tripId]/plan/transit/[transitId]` (`TransitComparatorScreen`)
  - `/trips/[tripId]/wishlist` (`WishlistScreen`), `/trips/[tripId]/places/add` (`AddPlaceScreen`)
  - `/trips/conflict/[operationId]` (`SyncConflictScreen` — hardened so Sync v3 conflicts are never misrouted into R1.1 `StructurePreviewScreen` or `MaterializationConflictScreen` or trip-only conflict handlers)

## 5. Explicit Out-of-Scope Boundaries (`B5.2`–`B5.4`, `R1.3`, `B6`)

- **Deferred to `B5.2`**: Full Monochrome Journeys redesign of Explore, Route Compare, Places/Wishlist, Add Place, and Trip Plan day editors.
- **Deferred to `B5.3`**: Interactive Today mutations, Ripple Shift / Disruption / Transport Switch UI, Needs Review resolution UI, Checklist/Booking/Lodging editors, Trip Lifecycle transitions (`Activate`, `Complete`, `Cancel`, `Archive`, `Restore`, `Delete`/`Trash`), and Sync v3 `REPREVIEW_REQUIRED` recovery editors.
- **Deferred to `B5.4` / `B6`**: Full multi-slice polish, native dark mode activation, Android launcher icon/splash packaging, and physical Android 16 / HyperOS 200% font-scale / participant usability device certification.
- **Deferred to `R1.3`**: Actual expenses, splits/refunds, Vault document encryption/download flows, and reminder delivery settings.
