# ADR-008: Map, Geocoding, Routing Provider & Fallback Strategy (`MAP-01`)

| Attribute | Value |
| --- | --- |
| Date / Version | `2026-12-07` / `v1.0` |
| Status | **Proposed — Ready for `R1.1` Sign-Off** (`DEC-03` resolved; bounded 1-day `MAP-01` discovery completed on accepted `R1.0` baseline `ab72091`) |
| Owners | Mobile + Backend + Technical Architect |
| Spike / Evidence | `MAP-01` — [MAP-01 Discovery Evidence Report](../spikes/map-01-evidence.md) |
| Related | [ADR-002 (Accepted)](002-mobile-native-architecture-and-local-storage.md), [ADR-003 (Accepted)](003-postgres-rls-and-data-access.md), [ADR-004 (Accepted)](004-sync-protocol-and-offline-engine.md), [ADR-005 (Accepted)](005-route-time-and-money-invariants.md), [ADR-006 (Accepted)](006-offline-security-and-private-vault-storage.md), [R1.1 Explore & Plan Implementation Plan](../r1-1-explore-and-plan-implementation-plan.md) |

> [!NOTE]
> `ADR-007` remains intentionally reserved for `JOB-01` (*Transactional outbox / job queue / notification deduplication*, required before `R1.2`). This record closes `DEC-03` (`MAP-01`) ahead of `R1.1 Explore & Plan`. Zero paid cloud resources were provisioned and zero AWS credits were spent during discovery.

---

## 1. Context and Decision Drivers

`R1.1 Explore & Plan` introduces place search, geocoding, reverse geocoding, 100-meter duplicate detection (`BR-03.5`), optional map visualization, and inter-leg / day-trip duration estimation (`BR-04.8`, `BR-03.10`). Provider selection is tightly constrained by TravelPartner's accepted architecture and pet-project economics:

1. **Offline-First 120-Day Persistence (`ADR-004`, `ADR-006`, `NFR-05`)**: User-selected place names, addresses, and coordinates MUST legally persist inside PostgreSQL (`public.places`) and encrypted per-account SQLCipher databases on mobile for offline travel up to 120 days without violating vendor caching/storage Terms of Service.
2. **Vietnam + International Coverage with Native Unicode Names (`NFR-27`, `ASR-15`)**: Must resolve Vietnamese diacritics (`Đà Lạt`, `Phố cổ Hội An`, `Vịnh Hạ Long`, `Chợ Bến Thành`), ASCII-stripped Vietnamese (`Ho Chi Minh`), and international native scripts (`京都市`, `Basílica de la Sagrada Família`) without forced transliteration.
3. **Zero-Revenue Pet-Project Cost Discipline (`R-06`, AWS Non-Dependency)**: Ongoing map/geocoding/routing cost must stay **`$0/month`** at R1 Solo pet-project traffic with **zero dependency on temporary AWS credits** and no credit-card trap or runaway overage billing.
4. **Resilient Degradation & Manual Fallback (`ASR-11`, `NFR-23`)**: Provider timeouts, `429` throttling, quota exhaustion, or Airplane Mode must NEVER block creating a `CandidateMainStop`, `TripLeg`, `DayTripDestination`, `InterLegTransit`, or `Place` / Wishlist entry.
5. **Mobile Runtime Compatibility (`ADR-002`, `ADR-006`)**: Any map tile or SDK integration on React Native `0.76.9` / Expo SDK `52` (`newArchEnabled: true`, `expo.sqlite.useSQLCipher=true`, `FLAG_SECURE`, `allowBackup="false"`, HTTPS-only `networkSecurityConfig`, and `MainActivity.kt` `ReactHost.reload` on live `fontScale` changes) must avoid vendor API keys in the client bundle and must not block core list-first planning flows.

---

## 2. Options Considered

| Option | Summary | Key Trade-offs | Verdict |
| --- | --- | --- | --- |
| **Option A — Adapter Ports + OSM-Ecosystem Free Stack (`Geoapify` online geocoding/routing + `Photon`/`Nominatim` zero-key dev fallback + Offline Haversine & Manual Fallback + Progressive `MapLibre v11` + `OpenFreeMap`)** | Backend `PlaceSearchProvider` & `RoutingEstimatorProvider` ports isolate vendor HTTP clients; Geoapify free tier (`3,000 credits/day`, permissive OSM storage terms) serves staging/prod; zero-key Photon/Nominatim serves local dev; deterministic Haversine + manual entry serves offline/outage; mobile stays list-first with progressive `@maplibre/maplibre-react-native` v11 + OpenFreeMap vector tiles. | OSM POI ranking occasionally prefers transit stops/terminals over parent airports (mitigated by showing top 3–5 suggestions + manual edit); requires visible OSM/Geoapify/OpenFreeMap attribution; MapLibre native binary adds APK size and requires native verification in `R1.1-B7`. | **Proposed (Recommended)** |
| **Option B — Google Maps Platform (Places New + Geocoding + Routes + `react-native-maps`)** | Industry-leading POI quality in Vietnam and globally. | **ToS violation for offline-first storage** (lat/lng cache capped at 30 days; place names/details cannot be cached; results cannot display off Google Maps); requires billing account; high overage (`$5–$32+/1k`). | **Rejected** |
| **Option C — Mapbox (Geocoding + Directions + Mapbox RN SDK)** | Strong vector maps and search UX. | Free Temporary Geocoding **strictly prohibits storing/caching coordinates**; Permanent Geocoding requires paid billing + Mapbox map lock-in; proprietary SDK telemetry/billing. | **Rejected** |
| **Option D — Amazon Location Service (GrabMaps for SEA + HERE global)** | Strong Vietnam POI/address accuracy via GrabMaps. | Requires AWS IAM/cloud provisioning; `IntendedUse=Storage` shifts calls to higher paid tier; **violates `$0` AWS credit non-dependency**; Advanced fields forbid long-term storage. | **Deferred (Swappable Adapter Only)** |
| **Option E — Public OSM Nominatim + OSRM Public Demo Directly in Production** | Zero API keys and zero cost. | Nominatim public server strictly forbids type-as-you-go autocomplete and caps globally at `1 req/s`; OSRM public demo explicitly forbids production SLA use. | **Rejected for Prod (Dev/Fallback Only)** |
| **Option F — Self-Hosted Nominatim / Photon + Valhalla / OSRM + PMTiles from Day 1** | Total sovereignty and unlimited quota. | High RAM/disk operational burden (~16–64 GB RAM + planet/regional imports) disproportionate for a Solo R1 pet project; **PMTiles** self-hosting remains a clean Phase-2 upgrade path for tiles only. | **Deferred Until Scale Justifies Ops Cost** |

---

## 3. Decision

### 3.1. Strict Backend Port / Adapter Isolation (Zero Vendor Coupling in Domain or Mobile)

1. **Application Ports (`backend/src/travel_partner/modules/places/application/ports.py`)**:
   - **`PlaceSearchProvider`**: `search_places(query, *, near_lat, near_lon, country_bias, language, limit) -> list[PlaceCandidate]` and `reverse_geocode(lat, lon, *, language) -> PlaceCandidate | None`.
   - **`RoutingEstimatorProvider`**: `estimate_route(origin, destination, *, mode) -> RouteDurationEstimate | None`.
   - Domain (`modules/places/domain/`) and application layers import **zero** vendor SDKs or `httpx` clients (enforced by `backend/tests/architecture/test_layer_boundaries.py`).
2. **API-Only Mobile Boundary (`ADR-002`, `ADR-003`)**:
   - Mobile clients call **only** TravelPartner FastAPI endpoints (`GET /api/v1/places/search`, `POST /api/v1/places/reverse`, `POST /api/v1/routing/estimate`).
   - **Zero** Geoapify / OpenRouteService / geocoding vendor API keys are ever embedded in `apps/mobile/` or `EXPO_PUBLIC_*` environment variables.
3. **Common Operational Resilience Controls (`technical-plan` §7.1)**:
   - Standardized internal DTOs carrying provenance: `source_type` (`PROVIDER_GEOAPIFY` | `PROVIDER_PHOTON` | `PROVIDER_NOMINATIM` | `PROVIDER_ORS` | `HAVERSINE_OFFLINE` | `MANUAL_USER` | `MANUAL_OVERRIDE`), `source_ref` (opaque provider/OSM ID), `observed_at_utc`, `expires_at_utc`, and `attribution_text`.
   - **Strict timeouts & circuit breaker**: `4.0s` upstream timeout, at most `1` retry on transient connection reset for idempotent `GET`s, per-account rate limiting, server-side response cache (TTL `24h` for forward/reverse search queries, `7d` for numeric route distance/duration pairs, keyed by normalized query/rounded coordinates — **zero user PII in cache keys**), daily quota soft-cap guard (`85%` warning metric, `95%` circuit-open to preserve quota), and Prometheus metrics (`tp_map_provider_requests_total`, `tp_map_provider_errors_total`, `tp_map_provider_cache_hits_total`).

### 3.2. Selected Provider Stack for `R1.1`

1. **Geocoding & Place Search**:
   - **Primary Online Adapter (Staging / Pet-Project Prod)**: **`GeoapifyPlaceSearchAdapter`** (configured via backend-only `TP_MAP_PROVIDER=geoapify` + `TP_GEOAPIFY_API_KEY`; documented `3,000 credits/day` free tier, permissive OSM/OpenAddresses persistence terms, supports prefix autocomplete + forward/reverse geocoding + `lang=en|vi`).
   - **Zero-Key Local Dev & Fallback Adapters**: **`PhotonPlaceSearchAdapter`** (`TP_MAP_PROVIDER=photon`, debounced `>= 400ms` & `>= 3` chars for local dev) and **`NominatimPlaceSearchAdapter`** (`TP_MAP_PROVIDER=nominatim`, explicit submit only, strict server-side `1 req/s` semaphore + mandatory cache, explicit custom `User-Agent`).
   - **Null / Offline-Only Adapter**: **`DisabledPlaceSearchAdapter`** (`TP_MAP_PROVIDER=none`, returns empty/degraded cleanly so local/CI runs work with zero external internet access).
   - **Mandatory Manual Entry Fallback**: Users can always create or edit a `Place` manually (`source_type = MANUAL_USER`, full Unicode `name` + optional `native_name`, `city`, `country_code`, optional `latitude`/`longitude`, explicit or leg-inherited IANA timezone), labeled `Unverified` and strictly private to the owner account (`BR-03.7`).
2. **Routing & Transit Duration Estimation**:
   - **Primary Online Adapter**: **`GeoapifyRoutingAdapter`** (shares the same `3,000 credits/day` free pool and single API key for `CAR`/`BUS`/`WALK`/`BIKE` road estimates) with **`OpenRouteServiceRoutingAdapter`** (`2,000` directions/day free) supported as a swappable secondary adapter via `TP_ROUTING_PROVIDER`. Store **only numeric `distance_km` and `duration_minutes` estimates + provenance** — never bulk-store or redistribute raw vendor geometries.
   - **Mandatory Deterministic Offline / Air / Ferry / Outage Fallback (`HaversineRoutingEstimator`)**: Runs identically in backend Python and mobile TypeScript when offline, when upstream fails/throttles, or for `PLANE`/`FERRY`/`TRAIN` modes: computes Haversine great-circle distance x mode detour factor (`1.25` road/bus — calibrated against live OSRM `1.23x–1.28x` probes — `1.15` rail, `1.0` air/ferry) divided by conservative speed bands plus standard terminal/check-in buffers, tagged `HAVERSINE_OFFLINE` and always overridable (`MANUAL_OVERRIDE`).
3. **Interactive Map Rendering on Mobile (`apps/mobile/`)**:
   - **List-First Core Architecture**: All R1.1 Explore, Comparison, Finalization, Legs/Day-Trips/Inter-Leg Transits, Structural Preview, and Wishlist screens function **100% without a map view** so offline travel, accessibility (`fontScale`), and CI tests never depend on remote tiles.
   - **Progressive Interactive Map (`R1.1-B7`)**: Use **`@maplibre/maplibre-react-native` v11+** (open-source BSD, Fabric/New Architecture compatible on Expo SDK `52` / RN `0.76.9`) paired with **OpenFreeMap** vector tiles (`https://tiles.openfreemap.org/styles/liberty`, verified `HTTP 200` in `106.7ms`, HTTPS-only, zero API key, `OpenFreeMap / © OpenMapTiles / © OpenStreetMap` attribution).
   - **Security & Stability Requirements for MapLibre Integration**: Must pass production Android APK verification (`build-r1-android-apk.mjs`) confirming zero SQLCipher native `.so` conflict (`libexpo-sqlite.so`), intact `FLAG_SECURE`, tile cache excluded from backups (`allowBackup="false"`), and clean unmount/remount across `MainActivity.kt` `ReactHost.reload()` live font-scale changes.

### 3.3. Persistence, Attribution & Deduplication Rules

- **User-Selected Snapshots Only**: Never scrape, bulk-prefetch, or mirror external provider catalogs. Persist only the specific `Place` records explicitly saved by a user to their Trip/Wishlist (with full Unicode `display_name` + `native_name`, coordinates, provenance, and attribution).
- **Mandatory Attribution Display**: Any screen displaying search results, map tiles, or provider-sourced place details must render concise visible attribution matching the active provenance (`© OpenStreetMap contributors`, plus `Powered by Geoapify` for Geoapify-sourced results and `OpenFreeMap / © OpenMapTiles` on map views).
- **100m Deduplication (`BR-03.5`)**: Runs strictly inside the user's own account/trip scope (never leaking another user's private `Unverified` places), checking (1) exact `(external_provider, external_place_id)`, then (2) PostGIS `ST_DWithin(..., 100)` (or Haversine `<= 100m` offline in SQLCipher) + case- and Vietnamese-diacritic-insensitive fuzzy name similarity -> soft prompt (`Use existing` vs `Create new anyway`).

---

## 4. Consequences, Risks & Rollback / Migration Path

### Positive Consequences
- **`$0/month` sustainable operation** with zero credit card required and zero dependency on expiring AWS credits.
- **100% legal 120-day offline SQLCipher persistence** of user-selected coordinates and place names.
- **Strong Vietnam & international Unicode coverage** verified live (`13/13` forward hits, `2/2` reverse, ASCII-stripped Vietnamese + Japanese Kanji + European diacritics).
- **Zero hard coupling**: Core R1.1 features (`R1.1-B1`–`R1.1-B6`) ship independently of native MapLibre packaging (`R1.1-B7`).

### Known Risks & Mitigations
- **OSM POI ranking quirks** (observed live: Photon ranked bus stop `Sân bay Nội Bài - Tuyến 86` above the airport; Nominatim matched Terminal T2): Mitigated by showing top 3–5 suggestions with locality/category sublabels, supporting category/layer filtering, and preserving manual edit/pin adjustment.
- **Geoapify free tier not yet live-probed with an API key**: Live verification of `GeoapifyPlaceSearchAdapter` and `GeoapifyRoutingAdapter` is an explicit acceptance check in `R1.1-B4` / `R1.1-B7` (if no Geoapify key is configured in local dev, `Photon`/`Nominatim`/`Disabled` adapters run cleanly with zero blocking).
- **MapLibre native binary coexistence with SQLCipher / Fabric**: Isolated into `R1.1-B7` with mandatory physical Android APK verification before merging; if any native conflict arises, core R1.1 ships list-first cleanly while MapLibre is deferred without blocking any R1.1 domain or sync batch.

### Rollback & Future Migration Path
- **Swapping Geocoding/Routing Provider**: Implement a new adapter class satisfying `PlaceSearchProvider` / `RoutingEstimatorProvider` (e.g., **Amazon Location Service / GrabMaps** if commercial SEA scale later justifies paid `IntendedUse=Storage`, or self-hosted **Photon / Valhalla**) and switch `TP_MAP_PROVIDER` / `TP_ROUTING_PROVIDER` via config — **zero database migration, domain change, or mobile release required**.
- **Swapping Vector Tile Hosting**: Replace the style JSON URL (`EXPO_PUBLIC_MAP_STYLE_URL`) from OpenFreeMap to self-hosted **Protomaps PMTiles** on S3/Cloudflare R2 (`~$5/mo` global or `< $1/mo` Vietnam+APAC extract) — **zero MapLibre code rewrite required**.
