# `MAP-01` Discovery Evidence Report: Map, Geocoding, Routing & Offline Fallback

| Attribute | Value |
| --- | --- |
| Date / Wall-Clock Window | `2026-12-07 10:40–10:55 +07:00` (within 1-day `MAP-01` P1 timebox) |
| Accepted `R1.0` Baseline | `ab72091` ([R1.0 Verification Evidence](../r1-0-walking-skeleton-evidence.md)) |
| Target Decision Record | [ADR-008: Map, Geocoding, Routing Provider & Fallback Strategy](../adr/008-map-geocoding-routing-and-fallback.md) (`DEC-03`, risk `R-06`) |
| Related Accepted ADRs | [ADR-002 (Mobile Native & Local Storage)](../adr/002-mobile-native-architecture-and-local-storage.md), [ADR-003 (Postgres RLS & PostGIS)](../adr/003-postgres-rls-and-data-access.md), [ADR-004 (Offline Sync)](../adr/004-sync-protocol-and-offline-engine.md), [ADR-005 (Route/Time/Money)](../adr/005-route-time-and-money-invariants.md), [ADR-006 (Offline Security)](../adr/006-offline-security-and-private-vault-storage.md) |
| Cloud / Cost Discipline | **Zero paid accounts provisioned; zero AWS credits spent (`$0`); zero vendor SDKs or API keys added to the repo.** |
| Raw Local Probe Capture (gitignored) | `.local/map01-live-probes.json` (zero secrets; includes all forward, reverse, OSRM, Liberty style, and `supplemental_probes` for `lang=en`, zero-hit, and TileJSON; respectful fair-use pacing `>= 1.15s` on OSM Nominatim) |
| Overall Spike Verdict | **PASS — `ADR-008` Proposed & Ready for `R1.1` Sign-Off** (all 5 evaluation axes answered with live zero-key probes cleanly separated from documented vendor policies) |

> [!IMPORTANT]
> **Strict Epistemic Separation (Live Probes vs. Documented Policies)**:
> - **Live-tested (`2026-12-07`, zero API keys, zero spend, all saved in `.local/map01-live-probes.json`)**: Public **OpenStreetMap Nominatim** (`13` forward + `2` reverse + `1` zero-hit queries), **Komoot Photon** (`13` forward + `1` `?lang=en` + `1` zero-hit queries), **OSRM public demo** (`3` driving routes compared against Haversine), and **OpenFreeMap** (`styles/liberty` + `planet` TileJSON).
> - **Documented vendor policy / pricing & npm peer review only (`NOT` live-probed with API keys or compiled natively in this batch)**: **Geoapify**, **OpenRouteService**, **Google Maps Platform**, **Mapbox**, **Amazon Location Service (GrabMaps / HERE)**, **LocationIQ**, **MapTiler Cloud**, **Protomaps PMTiles**, and **`@maplibre/maplibre-react-native`** (npm registry peer check: `v11.5.2` requires `expo >= 54.0.0`, `react >= 19.1.0`, `react-native >= 0.80.0` — incompatible with TravelPartner's accepted Expo `52.0.49` / React `18.3.1` / RN `0.76.9` baseline without an SDK upgrade; `v10.4.2` declares React 18 / RN `>= 0.59.9` peers but is unverified under `newArchEnabled: true` + SQLCipher). Before activating any keyed adapter or native map binary, execute a gated compatibility & smoke check.

---

## 1. Live Coverage & Vietnamese / Native Name Benchmarks (`2026-12-07`)

All live probes ran from the Windows `win32` host (`CPython 3.14.3`, `httpx`, custom `User-Agent: TravelPartner-MAP01-Discovery/0.1 (pet-project-eval; non-commercial)`) across **7 Vietnam** and **6 international** travel queries covering cities, landmarks, airports, day-trip candidates, 0-night stops, Vietnamese diacritics, ASCII-stripped Vietnamese, Japanese Kanji, and European diacritics.

### 1.1. Forward & Reverse Geocoding Results (OSM Nominatim vs. Komoot Photon)

| # | Region | Query | Nominatim Top Match (`Accept-Language: vi,en`) | Nominatim Native / `vi` / `en` Names | Photon Top Match (default) | Observed Notes & Quirks |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | Vietnam | `Hồ Chí Minh` | `Thành phố Hồ Chí Minh, Việt Nam` (`10.7737, 106.7166`, `814ms`) | native: `Thành phố Hồ Chí Minh`; `vi`: same; `en`: `Ho Chi Minh City` | `Thành phố Hồ Chí Minh` (`VN`, `857ms` cold TLS) | Exact city match on both; full diacritics preserved. |
| 2 | Vietnam | `Ho Chi Minh` | `Thành phố Hồ Chí Minh, Việt Nam` (`10.7737, 106.7166`, `326ms`) | native: `Thành phố Hồ Chí Minh`; `en`: `Ho Chi Minh City` | `Thành phố Hồ Chí Minh` (`VN`, `212ms`) | **ASCII-stripped Vietnamese matches identically** to diacritic query on both engines. |
| 3 | Vietnam | `Phố cổ Hội An` | `Phố cổ Hội An, ..., Thành phố Đà Nẵng, Việt Nam` (`15.8771, 108.3287`, `665ms`) | native: `Hoi An Old Town`; `vi`: `Phố cổ Hội An`; `en`: `Hoi An Old Town` | `Phố cổ Hội An`, `Đà Nẵng` (`216ms`) | Exact landmark match; OSM reflects Vietnam's 2025 administrative reform hierarchy (`Đà Nẵng`). |
| 4 | Vietnam | `Đà Lạt` | `Thành phố Đà Lạt, ..., Tỉnh Lâm Đồng, Việt Nam` (`11.9083, 108.4572`, `684ms`) | native: `Thành phố Đà Lạt`; `en`: `Đà Lạt` | `Đà Lạt` (`11.9402, 108.4376`, `223ms`) | Exact city match; `Đ` and tone marks handled cleanly. |
| 5 | Vietnam | `Vịnh Hạ Long` | `Vịnh Hạ Long, Thành phố Quảng Ninh, Việt Nam` (`20.9084, 107.0683`, `279ms`) | native: `Vịnh Hạ Long`; `en`: `Hạ Long Bay` | `Vịnh Hạ Long`, `Quảng Ninh` (`212ms`) | Exact UNESCO day-trip / destination match with both `vi` and `en` names. |
| 6 | Vietnam | `Sân bay Nội Bài` | `Sân bay Nội Bài (Nhà ga T2), Hà Nội` (`21.2170, 105.7937`, `262ms`) | native: `Sân bay Nội Bài (Nhà ga T2)` | `Sân bay Nội Bài - Tuyến 86`, `Hà Nội` (`271ms`) | **Ranking quirk**: Nominatim matched T2 terminal POI; Photon rank #1 matched airport bus stop (`Tuyến 86`). UI MUST show top 3–5 candidates with category/sublabel so user picks the right node. |
| 7 | Vietnam | `Chợ Bến Thành` | `Chợ Bến Thành, Phường Bến Thành, TP.HCM` (`10.7725, 106.6980`, `719ms`) | native: `Chợ Bến Thành`; `en`: `Ben Thanh Market` | `Chợ Bến Thành`, `TP.HCM` (`210ms`) | Exact POI match + full street/ward address + English alternate name. |
| 8 | International | `Kyoto, Japan` | `Kyōto, Kyoto Prefecture, Nhật Bản` (`35.0116, 135.7681`, `760ms`) | native: `京都市`; `vi`: `Kyōto`; `en`: `Kyoto` | `京都市`, `日本` (`242ms`; with `lang=en`: `Kyoto, Kyoto Prefecture, Japan`) | **Clean dual-name extraction**: OSM stores both native script (`京都市`) and English (`Kyoto`). |
| 9 | International | `京都` | `Kyoto, Shimogyo Ward, Kyōto, Nhật Bản` (`34.9847, 135.7577`, `330ms`) | native: `京都`; `en`: `Kyoto` | `京都`, `京都市` (`235ms`) | Native Kanji accepted cleanly; rank #1 resolved to Kyoto Station while city polygon appeared in top 3. |
| 10 | International | `Kamakura, Japan` | `Kamakura, Kanagawa Prefecture, Nhật Bản` (`35.3193, 139.5470`, `702ms`) | native: `鎌倉市`; `en`: `Kamakura` | `鎌倉市`, `日本` (`211ms`) | Exact 0-night stop / day-trip candidate match with native Kanji. |
| 11 | International | `Champs-Élysées, Paris` | `Champs Élysées, 8th Arrondissement, Paris` (`48.8708, 2.3053`, `279ms`) | native: `Champs Élysées` | `Avenue des Champs-Élysées`, `Paris` (`241ms`) | French diacritics preserved cleanly. |
| 12 | International | `Sagrada Família, Barcelona` | `Basilica of the Holy Family, Barcelona` (`41.4035, 2.1744`, `410ms`) | native: `Basílica de la Sagrada Família`; `en`: `Basilica of the Holy Family` | `Sagrada Família`, `Barcelona` (`217ms`) | Catalan/Spanish diacritics preserved cleanly. |
| 13 | International | `Changi Airport, Singapore` | `Changi Airport, East Region, Singapore` (`1.3576, 103.9885`, `659ms`) | native: `Changi Airport`; `en`: `Changi Airport` | `Changi Airport`, `Singapore` (`209ms`) | Exact international transit-hub match. |
| R1 | Reverse (VN) | `10.7725, 106.6980` | `Công trường Quách Thị Trang, Khu phố 1, Phường Bến Thành, Thành phố Hồ Chí Minh, 71009, Việt Nam` (`712ms`) | `country_code = vn` | *(Not probed on Photon)* | Accurate street/ward/city reverse lookup with full Vietnamese diacritics. |
| R2 | Reverse (JP) | `35.0116, 135.7681` | `京都市役所, Nakagyo Ward, Kyōto, Kyoto Prefecture, 604-8571, Nhật Bản` (`385ms`) | `country_code = jp` | *(Not probed on Photon)* | Native Japanese landmark name + localized hierarchy returned cleanly. |
| Z1 | Zero-hit | `zzz_nonexistent_tp_place_99999` | `HTTP 200`, `0` results | — | `HTTP 200`, `0` results | Clean empty-state contract triggering manual place creation. |

**Key Coverage Takeaway**: OpenStreetMap-derived datasets (used by Geoapify, Nominatim, Photon, OpenRouteService, OSRM, OpenFreeMap, and Protomaps) achieved **13/13 forward hits** across Vietnam and international destinations, preserved Vietnamese diacritics (`Đà Lạt`, `Phố cổ Hội An`, `Vịnh Hạ Long`, `Chợ Bến Thành`) and native scripts (`京都市`, `鎌倉市`, `Basílica de la Sagrada Família`) without forced transliteration, and handled ASCII-stripped Vietnamese (`Ho Chi Minh` -> `Thành phố Hồ Chí Minh`). However, OSM POI search can rank secondary transit stops or stations above parent airports/cities (e.g., `Sân bay Nội Bài - Tuyến 86` on Photon), reinforcing two UX rules: (1) always display **3–5 selectable candidates** with locality/category sublabels rather than auto-picking rank #1 silently, and (2) keep **manual entry & manual pin editing** first-class (`NFR-23`, `BR-03.7`).

### 1.2. Live Routing vs. Offline Haversine Fallback Comparison (`OSRM Public Demo`)

| Route | Coordinates | Offline Haversine (`km`) | Live OSRM Road (`km`) | Live OSRM Duration (`min`) | Observed Detour Ratio (`road / haversine`) | Latency (`ms`) |
| --- | --- | --- | --- | --- | --- | --- |
| `Ho Chi Minh City -> Da Lat` (VN domestic) | `(10.7769, 106.7009) -> (11.9404, 108.4583)` | `231.17` | `296.09` | `225.9` (~3h 46m) | **`1.28x`** | `673.2` |
| `Da Nang -> Hoi An` (VN day-trip) | `(16.0544, 108.2022) -> (15.8801, 108.3380)` | `24.22` | `30.53` | `28.6` | **`1.26x`** | `214.3` |
| `Tokyo -> Kyoto` (Intl inter-city) | `(35.6812, 139.7671) -> (34.9858, 135.7588)` | `371.71` | `456.41` | `337.5` (~5h 38m) | **`1.23x`** | `217.9` |

**Key Routing Takeaway**: Road detour ratios clustered tightly around **`1.23x–1.28x`** across Vietnam coastal, Vietnam highland, and Japan expressway corridors. A deterministic offline fallback using `haversine_km * mode_detour_factor` (`1.25` road/bus, `1.15` rail, `1.0` air/ferry) plus conservative transport-mode speed bands and fixed check-in/transfer buffers provides reliable, reproducible offline duration estimates whenever the device is offline, a route crosses water/air, or the routing provider is unreachable — always clearly labeled `HAVERSINE_OFFLINE` and overridable by the user (`MANUAL_OVERRIDE`).

### 1.3. Live Vector Tile Style & TileJSON Verification (`OpenFreeMap`)

- `GET https://tiles.openfreemap.org/styles/liberty` -> **`HTTP 200`** in **`106.7ms`**, `111` vector style layers (`openmaptiles`, `ne2_shaded`), remote glyphs and sprites available, **zero API key required**.
- `GET https://tiles.openfreemap.org/planet` -> **`HTTP 200`**, `maxzoom: 14` (overzooms smoothly in MapLibre), required attribution string: `OpenFreeMap | © OpenMapTiles | Data from OpenStreetMap`.

---

## 2. Licensing, Caching/Offline Persistence, Quotas & Cost Comparison (Documented Vendor Terms)

> [!NOTE]
> The table below summarizes **documented public vendor policies and pricing as researched on `2026-12-07`** (not live-billed API probes). Because TravelPartner is an **offline-first, zero-revenue pet project** whose Trips persist locally in encrypted SQLCipher for up to **120 days offline** (`ADR-004`, `ADR-006`) and has **`$0` budgeted for AWS Location Service or paid map APIs**, **coordinate/place persistence legality** and **permanent free-tier viability** are hard disqualifiers.

| Provider / Stack | Capabilities | Free Tier & Rate Limit | Commercial / Pet-Project Rights | Persisting User-Selected Coords & Names in DB / SQLCipher? | Mandatory Attribution | Offline / Caching Fit for TravelPartner | Verdict |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **Geoapify** *(Documented)* | Autocomplete, Forward/Reverse Geocoding, Places, Routing | **`3,000` credits/day** (free, no card required for free tier) | Yes (free tier allows commercial with attribution) | **Yes (Permissive)** — OSM / OpenAddresses-based terms permit caching and storing geocoded results in internal app DBs. | `"Powered by Geoapify"` + `"© OpenStreetMap contributors"` | **Excellent** — single API key covers geocoding + routing; user-selected place snapshots legally persist offline in PostgreSQL + SQLCipher. | **Recommended Primary Online Adapter** |
| **OSM Nominatim (Public)** *(Live + Documented)* | Forward & Reverse Geocoding | **`1 req/s` global cap**; zero bulk; **NO keystroke autocomplete** | Yes (ODbL) | **Yes (Caching mandatory)** — ODbL attribution required; storing user-selected place coordinates is standard. | `"© OpenStreetMap contributors"` (ODbL link) | **Good for explicit submit / dev fallback**, unsuitable for live type-as-you-go autocomplete on public server. | **Zero-Key Dev / Explicit-Search Fallback** |
| **Komoot Photon (Public / Self-Host)** *(Live + Documented)* | Prefix Autocomplete, Forward/Reverse | Fair-use public server (no SLA; `~1 req/s` recommended); self-host unlimited | Yes (Apache 2.0 / OSM ODbL) | **Yes** (OSM ODbL data) | `"© OpenStreetMap contributors"` | **Good for zero-key local dev**, no SLA on public host; self-hosting requires OpenSearch RAM (~4–16 GB). | **Zero-Key Local Dev Adapter** |
| **OpenRouteService (HeiGIT)** *(Documented)* | Directions (car/walk/bike), Isochrones, Pelias Geocode | **`2,000` routing req/day** (`40/min`), `1,000` geocode/day | Yes (CC-BY-SA 4.0) | Numeric distance/duration metrics usable internally; strict no-PII rule; raw route geometry redistribution requires CC-BY-SA credit. | `"© openrouteservice.org by HeiGIT | © OpenStreetMap contributors"` | **Strong backup routing adapter** (secondary to Geoapify Routing if quota split needed). | **Optional Secondary Routing Adapter** |
| **OSRM Public Demo** *(Live + Documented)* | Driving Routing | Demo-only server (~5k req/min global); **not for production** | Demo only (self-host BSD-2-Clause) | N/A for public demo | `"© OpenStreetMap contributors"` | **Discovery/dev benchmark only** — explicitly prohibited for production SLA. | **Discovery Only (Do Not Ship Public Demo in Prod)** |
| **OpenFreeMap + MapLibre RN (Gated)** *(Live Tiles + Verified npm Peers)* | Vector Map Tiles + Open-Source Native Map Renderer | **Completely free** public tiles, zero API key; BSD-licensed MapLibre | Yes (OSM ODbL + OpenMapTiles) | OpenFreeMap permits bounded offline tile downloads (documented cap: `<= 3,000` tiles / `50 MB` with unique User-Agent); MapLibre has zero SDK lock-in. | `"OpenFreeMap | © OpenMapTiles | © OpenStreetMap contributors"` | **Tiles excellent** (upgradeable to self-hosted **Protomaps PMTiles** ~`$5/mo`), **but native RN SDK is version-gated**: `v11.5.2` requires `expo >= 54`, `react >= 19.1`, `react-native >= 0.80` (incompatible with accepted Expo `52` / RN `0.76.9`); `v10.4.2` matches React 18 peers via legacy interop but is unverified with `newArchEnabled: true` + SQLCipher. | **Recommended Tiles; Native Map SDK Explicitly Gated Pre-`B7` / Post-Expo-54** |
| **Google Maps Platform** *(Documented)* | Places (New), Geocoding, Routes, Maps SDK | Per-SKU monthly caps (e.g., `10k` Geocode/Autocomplete, `5k` Text Search Pro; old `$200` credit retired); **billing account required** | Paid overages (`$5–$32+/1k`) | **NO** — strictly forbids caching lat/lng `> 30` days, forbids caching place names/details (only `place_id` exempt), and forbids rendering geocoded points on non-Google maps. | Google logo + ToS | **Incompatible** with 120-day offline SQLCipher storage and non-Google/list-first display. | **Rejected for R1** |
| **Mapbox** *(Documented)* | Geocoding, Search Box, Directions, Vector Tiles | `100k` Temporary Geocodes/mo free | Paid overages | **NO on Free Tier** — Temporary Geocoding strictly prohibits storing/caching coordinates in any DB/SQLite; Permanent Geocoding requires paid billing + Mapbox map lock-in. | Mapbox logo + OSM | **Incompatible** with `$0` pet-project offline persistence. | **Rejected for R1** |
| **Amazon Location Service (GrabMaps / HERE)** *(Documented)* | Places, Geocoding, Routes, Maps (strong SEA via GrabMaps) | Pay-per-request (no permanent free tier for `Storage`); **spends AWS credits** | Commercial AWS ToS | Requires explicit `IntendedUse=Storage` (higher paid tier) for any caching/persistence; Advanced fields prohibit long-term storage. | GrabMaps / HERE attribution | **Violates `$0` AWS credit non-dependency rule** (`aws-strategy`); keep swappable behind adapter port if commercial SEA scale later justifies GrabMaps spend. | **Deferred (Swappable Future Adapter Only)** |
| **LocationIQ** *(Documented)* | OSM Geocoding, Autocomplete | `5,000` req/day (`2 req/s`) free | Yes with backlink | **NO on Free Tier** — free caching strictly capped at **48 hours** max (`~$45/mo` paid). | `"Search by LocationIQ.com"` + OSM | **Incompatible** with 120-day offline SQLCipher trips. | **Rejected for R1** |
| **MapTiler Cloud** *(Documented)* | Vector Tiles, Geocoding | `5k` map sessions / `100k` API req/mo free | **Non-commercial only on free tier** (`$30/mo` Flex) | Dynamic tile offline caching restricted; commercial rights require paid tier. | MapTiler logo + OSM | Weaker licensing fit than OpenFreeMap / Geoapify for free tier. | **Rejected for R1** |

---

## 3. Provider Failure Modes & Mandatory Degraded / Offline Fallback Matrix

| Failure Mode | Trigger / Signal | Backend Adapter Behavior (`modules/places/`) | Mobile UX Behavior |
| --- | --- | --- | --- |
| **Device Offline (`NETWORK_OFFLINE`)** | Airplane mode or unreachable backend | Not invoked | Search bar displays `"Offline — search cached wishlist or add place manually"`; user creates Place manually (`source_type = MANUAL_USER`, optional coordinates) and estimates transit duration via local deterministic **Haversine + mode speed-band** calculator (`HAVERSINE_OFFLINE`) or manual entry (`MANUAL_OVERRIDE`). Zero planning flow blocked. |
| **Zero Results (`HTTP 200, []`)** | Obscure local shop, homestay, or typo | Returns empty list + `manual_fallback_available: true` | Shows `"No matching places found — Create '<query>' manually"` one-tap CTA preserving exact Unicode text. |
| **Rate Limit / Quota Exhausted (`429` or daily budget guard hit)** | Upstream `429` or internal daily quota counter `>= 90%` | Circuit breaker opens (`60s` cooldown), logs sanitized quota metric (`provider_quota_exhausted`), optionally falls back to secondary adapter (e.g., cached Nominatim on explicit submit), or returns typed `503 PROVIDER_UNAVAILABLE` with `Retry-After`. | Non-blocking banner `"Map search is temporarily busy — add place manually or retry later"`; manual entry & existing cached Wishlist stay 100% usable. |
| **Upstream Outage / Timeout (`5xx` / timeout `> 4s`)** | Provider slow/down | Strict `4.0s` HTTP timeout, `1` bounded retry only on idempotent `GET` network reset, then circuit breaker + `503 PROVIDER_UNAVAILABLE` (zero raw provider URL/key leaked). | Immediate fallback to manual place entry / Haversine duration estimate; never blocks saving a Candidate Stop, Leg, Transit, or Wishlist item. |
| **Map Tile Outage / No Native Map Binary** | OpenFreeMap unreachable or offline | N/A (client-side tiles) | List/card itinerary, stop timeline, and Wishlist remain primary UI (`list-first`); map card gracefully degrades to `"Map tiles unavailable offline"` with coordinate chips and list toggle. |

---

## 4. `MAP-01` Exit Criteria Verification

- [x] **Vietnam & international coverage benchmarked** (`13/13` forward hits on Nominatim & Photon, `2/2` reverse, `3/3` OSRM road routes, OpenFreeMap style + TileJSON).
- [x] **Vietnamese & native names verified** (`Hồ Chí Minh`, `Ho Chi Minh`, `Phố cổ Hội An`, `Đà Lạt`, `Vịnh Hạ Long`, `Sân bay Nội Bài`, `Chợ Bến Thành`, `京都市`, `鎌倉市`, `Champs-Élysées`, `Basílica de la Sagrada Família`).
- [x] **Licensing, attribution, caching/offline persistence, quotas & cost compared** with clear separation between live probes and documented policies.
- [x] **Failure behavior & manual fallback specified** (zero blocking on offline/outage/quota).
- [x] **Pet-project provider/adapter strategy recorded in [ADR-008](../adr/008-map-geocoding-routing-and-fallback.md)** with zero paid provisioning and zero AWS credit spend.
