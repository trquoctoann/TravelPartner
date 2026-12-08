/**
 * Canonical backend wire DTO normalizers, locality identity matching, and 3-step duplicate
 * detection helpers for R1.1 Explore, Plan, Budget, Transit, and Places/Wishlist screens.
 *
 * Strictly pure TypeScript and Hermes-safe (zero Node built-ins or `Buffer`).
 * Mirrors backend modules:
 * - `backend/src/travel_partner/modules/places/domain/locality.py`
 * - `backend/src/travel_partner/modules/places/domain/deduplication.py`
 * - `backend/src/travel_partner/modules/itinerary/domain/records.py`
 * - `backend/src/travel_partner/modules/finance/domain/records.py`
 * - `backend/src/travel_partner/modules/sync/application/r1_1_handlers.py`
 */

import { convertMoneyTs, createFxSnapshotTs, createMoneyTs, type RoundingMode } from "@/domain/money";
import type { DuplicateCandidateResponseDto } from "@/platform/api/errors";

export const CURRENCY_REGISTRY_VERSION = "iso4217-subset/v1";

export const VALID_COST_CATEGORIES = [
  "MAIN_TICKET",
  "LODGING",
  "FOOD",
  "LOCAL_TRANSIT",
  "INTER_LEG_TRANSIT",
  "SIGHTSEEING",
  "VISA_DOCS",
  "INSURANCE",
  "CONTINGENCY",
  "OVERLAP_LODGING",
  "OTHER",
] as const;

export type ValidCostCategory = (typeof VALID_COST_CATEGORIES)[number];

const VALID_COST_CATEGORY_SET: ReadonlySet<string> = new Set(VALID_COST_CATEGORIES);

const COST_CATEGORY_ALIASES: Readonly<Record<string, ValidCostCategory>> = {
  FLIGHT: "MAIN_TICKET",
  FLIGHTS: "MAIN_TICKET",
  AIRFARE: "MAIN_TICKET",
  TICKET: "MAIN_TICKET",
  HOTEL: "LODGING",
  ACCOMMODATION: "LODGING",
  STAY: "LODGING",
  DINING: "FOOD",
  MEALS: "FOOD",
  RESTAURANT: "FOOD",
  TRANSIT: "LOCAL_TRANSIT",
  TRANSPORT: "LOCAL_TRANSIT",
  TRAIN: "INTER_LEG_TRANSIT",
  BUS: "INTER_LEG_TRANSIT",
  ACTIVITIES: "SIGHTSEEING",
  TOURS: "SIGHTSEEING",
  VISA: "VISA_DOCS",
  DOCS: "VISA_DOCS",
  PASSPORT: "VISA_DOCS",
  BUFFER: "CONTINGENCY",
  OVERLAP: "OVERLAP_LODGING",
};

/**
 * Normalizes any user-entered or preset category label into a strict backend-accepted
 * `_VALID_COST_CATEGORIES` enum value so `route.cost_line.upsert` and `budget.estimate.upsert`
 * never fail backend `literal_error` validation.
 */
export function normalizeCostCategory(raw: string): ValidCostCategory {
  const upper = raw
    .trim()
    .toUpperCase()
    .replace(/[^A-Z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "");
  if (VALID_COST_CATEGORY_SET.has(upper)) {
    return upper as ValidCostCategory;
  }
  if (COST_CATEGORY_ALIASES[upper]) {
    return COST_CATEGORY_ALIASES[upper]!;
  }
  if (upper.includes("FLIGHT") || upper.includes("TICKET")) return "MAIN_TICKET";
  if (upper.includes("OVERLAP")) return "OVERLAP_LODGING";
  if (upper.includes("LODG") || upper.includes("HOTEL")) return "LODGING";
  if (upper.includes("FOOD") || upper.includes("MEAL") || upper.includes("DIN")) return "FOOD";
  if (upper.includes("VISA") || upper.includes("DOC")) return "VISA_DOCS";
  if (upper.includes("INSUR")) return "INSURANCE";
  if (upper.includes("INTER") && upper.includes("TRANSIT")) return "INTER_LEG_TRANSIT";
  if (upper.includes("TRANSIT") || upper.includes("TRANSPORT")) return "LOCAL_TRANSIT";
  if (upper.includes("SIGHT") || upper.includes("TOUR") || upper.includes("MUSEUM")) {
    return "SIGHTSEEING";
  }
  if (upper.includes("CONTING")) return "CONTINGENCY";
  return "OTHER";
}

// ---------------------------------------------------------------------------
// Canonical Locality Resolver (exact mirror of backend `places/domain/locality.py`)
// ---------------------------------------------------------------------------

type LocalityEntry = readonly [string, string, readonly string[]];

const CANONICAL_LOCALITIES: readonly LocalityEntry[] = [
  // Vietnam (VN)
  ["VN", "hanoi", ["han", "hanoi", "ha noi", "ha-noi", "hanoi city"]],
  [
    "VN",
    "ho-chi-minh",
    [
      "sgn",
      "ho chi minh",
      "ho chi minh city",
      "hochiminh",
      "hcmc",
      "tphcm",
      "tp hcm",
      "hcm",
      "saigon",
      "sai gon",
    ],
  ],
  ["VN", "da-nang", ["dad", "da nang", "danang"]],
  ["VN", "hue", ["hui", "hue"]],
  ["VN", "hoi-an", ["hoi", "hoi an", "hoian"]],
  ["VN", "da-lat", ["dli", "da lat", "dalat"]],
  ["VN", "nha-trang", ["cxr", "nha", "nha trang", "nhatrang", "cam ranh"]],
  ["VN", "phu-quoc", ["pqc", "phu quoc", "phuquoc"]],
  ["VN", "ha-long", ["vdo", "ha long", "halong", "ha long bay"]],
  ["VN", "hai-phong", ["hph", "hai phong", "haiphong"]],
  ["VN", "can-tho", ["vca", "can tho", "cantho"]],
  ["VN", "vinh", ["vii", "vinh"]],
  ["VN", "quy-nhon", ["uih", "quy nhon", "quynhon"]],
  ["VN", "ninh-binh", ["ninh binh", "ninhbinh"]],
  ["VN", "sa-pa", ["sa pa", "sapa"]],
  ["VN", "vung-tau", ["vtg", "vung tau", "vungtau"]],
  // Japan (JP)
  ["JP", "tokyo", ["tyo", "hnd", "nrt", "tokyo", "東京", "東京都"]],
  ["JP", "kyoto", ["kyo", "uky", "kyoto", "京都", "京都市"]],
  ["JP", "osaka", ["osa", "kix", "itm", "osaka", "大阪", "大阪市"]],
  ["JP", "nikko", ["nikko", "日光", "日光市"]],
  ["JP", "kamakura", ["kamakura", "鎌倉", "鎌倉市"]],
  ["JP", "nara", ["nara", "奈良", "奈良市"]],
  ["JP", "hakone", ["hakone", "箱根", "箱根町"]],
  ["JP", "yokohama", ["yokohama", "横浜", "横浜市"]],
  ["JP", "kobe", ["ukb", "kobe", "神戸", "神戸市"]],
  ["JP", "nagoya", ["ngo", "nagoya", "名古屋", "名古屋市"]],
  ["JP", "sapporo", ["spk", "cts", "okd", "sapporo", "札幌", "札幌市"]],
  ["JP", "fukuoka", ["fuk", "fukuoka", "福岡", "福岡市"]],
  ["JP", "hiroshima", ["hij", "hiroshima", "広島", "広島市"]],
  ["JP", "naha", ["oka", "naha", "okinawa", "那覇", "那覇市", "沖縄"]],
  ["JP", "kanazawa", ["kanazawa", "金沢", "金沢市"]],
  ["JP", "sendai", ["sdj", "sendai", "仙台", "仙台市"]],
  ["JP", "takayama", ["takayama", "高山", "高山市"]],
  ["JP", "kawaguchiko", ["kawaguchiko", "fujikawaguchiko", "河口湖"]],
  // Asia-Pacific
  ["SG", "singapore", ["sin", "singapore"]],
  ["TH", "bangkok", ["bkk", "dmk", "bangkok", "krung thep"]],
  ["TH", "chiang-mai", ["cnx", "chiang mai", "chiangmai"]],
  ["TH", "phuket", ["hkt", "phuket"]],
  ["TH", "krabi", ["kbv", "krabi"]],
  ["KR", "seoul", ["sel", "icn", "gmp", "seoul", "서울", "서울특별시"]],
  ["KR", "busan", ["pus", "busan", "pusan", "부산", "부산광역시"]],
  ["KR", "jeju", ["cju", "jeju", "제주", "제주시"]],
  ["TW", "taipei", ["tpe", "tsa", "taipei", "台北", "臺北", "台北市", "臺北市"]],
  ["TW", "kaohsiung", ["khh", "kaohsiung", "高雄", "高雄市"]],
  ["HK", "hong-kong", ["hkg", "hong kong", "hongkong", "香港"]],
  ["MO", "macau", ["mfm", "macau", "macao", "澳門"]],
  ["MY", "kuala-lumpur", ["kul", "kuala lumpur", "kualalumpur"]],
  ["MY", "penang", ["pen", "penang", "george town"]],
  ["ID", "bali", ["dps", "bali", "denpasar"]],
  ["ID", "jakarta", ["jkt", "cgk", "jakarta"]],
  ["PH", "manila", ["mnl", "manila"]],
  ["PH", "cebu", ["ceb", "cebu"]],
  ["KH", "siem-reap", ["rep", "sai", "siem reap", "siemreap"]],
  ["KH", "phnom-penh", ["pnh", "phnom penh", "phnompenh"]],
  ["LA", "luang-prabang", ["lpq", "luang prabang", "luangprabang"]],
  ["LA", "vientiane", ["vte", "vientiane"]],
  ["CN", "beijing", ["bjs", "pek", "pkx", "beijing", "北京", "北京市"]],
  ["CN", "shanghai", ["sha", "pvg", "shanghai", "上海", "上海市"]],
  ["CN", "guangzhou", ["can", "guangzhou", "广州", "广州市"]],
  ["CN", "shenzhen", ["szx", "shenzhen", "深圳", "深圳市"]],
  ["CN", "chengdu", ["ctu", "tfu", "chengdu", "成都", "成都市"]],
  ["AU", "sydney", ["syd", "sydney"]],
  ["AU", "melbourne", ["mel", "melbourne"]],
  ["AU", "brisbane", ["bne", "brisbane"]],
  ["NZ", "auckland", ["akl", "auckland"]],
  ["NZ", "queenstown", ["zqn", "queenstown"]],
  // Europe, Middle East & Americas
  ["GB", "london", ["lon", "lhr", "lgw", "stn", "ltn", "lcy", "london"]],
  ["GB", "edinburgh", ["edi", "edinburgh"]],
  ["GB", "manchester", ["man", "manchester"]],
  ["FR", "paris", ["par", "cdg", "ory", "paris"]],
  ["FR", "nice", ["nce", "nice"]],
  ["FR", "lyon", ["lys", "lyon"]],
  ["IT", "rome", ["rom", "fco", "cia", "rome", "roma"]],
  ["IT", "milan", ["mil", "mxp", "lin", "milan", "milano"]],
  ["IT", "venice", ["vce", "venice", "venezia"]],
  ["IT", "florence", ["flr", "florence", "firenze"]],
  ["IT", "naples", ["nap", "naples", "napoli"]],
  ["ES", "barcelona", ["bcn", "barcelona"]],
  ["ES", "madrid", ["mad", "madrid"]],
  ["ES", "seville", ["svq", "seville", "sevilla"]],
  ["NL", "amsterdam", ["ams", "amsterdam"]],
  ["DE", "berlin", ["ber", "berlin"]],
  ["DE", "munich", ["muc", "munich", "munchen"]],
  ["DE", "frankfurt", ["fra", "frankfurt"]],
  ["CH", "zurich", ["zrh", "zurich"]],
  ["CH", "geneva", ["gva", "geneva", "geneve"]],
  ["AT", "vienna", ["vie", "vienna", "wien"]],
  ["CZ", "prague", ["prg", "prague", "praha"]],
  ["PT", "lisbon", ["lis", "lisbon", "lisboa"]],
  ["PT", "porto", ["opo", "porto"]],
  ["GR", "athens", ["ath", "athens"]],
  ["GR", "santorini", ["jtr", "santorini", "thira"]],
  ["TR", "istanbul", ["ist", "saw", "istanbul"]],
  ["AE", "dubai", ["dxb", "dubai"]],
  ["AE", "abu-dhabi", ["auh", "abu dhabi", "abudhabi"]],
  ["QA", "doha", ["doh", "doha"]],
  ["US", "new-york", ["nyc", "jfk", "lga", "ewr", "new york", "new york city", "newyork"]],
  ["US", "boston", ["bos", "boston"]],
  ["US", "los-angeles", ["lax", "los angeles", "losangeles"]],
  ["US", "san-francisco", ["sfo", "san francisco", "sanfrancisco"]],
  ["US", "chicago", ["chi", "ord", "mdw", "chicago"]],
  ["US", "seattle", ["sea", "seattle"]],
  ["US", "miami", ["mia", "miami"]],
  ["US", "las-vegas", ["las", "las vegas", "lasvegas"]],
  ["US", "washington", ["was", "dca", "iad", "washington", "washington dc"]],
  ["US", "honolulu", ["hnl", "honolulu"]],
  ["CA", "toronto", ["yto", "yyz", "toronto"]],
  ["CA", "vancouver", ["yvr", "vancouver"]],
  ["CA", "montreal", ["ymq", "yul", "montreal"]],
];

const LATIN_PREFIXES = ["thanh pho ", "tp ", "city of "] as const;
const LATIN_SUFFIXES = [" city", " metropolis", " prefecture", " municipality"] as const;
const CJK_SUFFIXES = ["특별시", "광역시", "市", "都", "府", "県", "町"] as const;

/**
 * Folds Vietnamese diacritics (`đ/Đ -> d`, combining marks) while preserving non-Latin scripts
 * (Japanese, Korean, Chinese) in a Hermes-safe way.
 */
export function foldVietnameseText(raw: string): string {
  const replaced = raw.replace(/đ/g, "d").replace(/Đ/g, "D");
  const decomposed = replaced.normalize("NFKD").replace(/[\u0300-\u036f]/g, "");
  return decomposed
    .toLowerCase()
    .replace(/[^\da-z\u00c0-\u024f\u1e00-\u1eff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+/g, " ")
    .trim()
    .replace(/\s+/g, " ");
}

function stripAdminWrappers(folded: string): string {
  let cleaned = folded;
  for (const prefix of LATIN_PREFIXES) {
    if (cleaned.startsWith(prefix) && cleaned.length > prefix.length) {
      cleaned = cleaned.slice(prefix.length).trim();
    }
  }
  for (const suffix of LATIN_SUFFIXES) {
    if (cleaned.endsWith(suffix) && cleaned.length > suffix.length) {
      cleaned = cleaned.slice(0, -suffix.length).trim();
    }
  }
  for (const suffix of CJK_SUFFIXES) {
    if (cleaned.endsWith(suffix) && cleaned.length > suffix.length) {
      cleaned = cleaned.slice(0, -suffix.length).trim();
    }
  }
  return cleaned;
}

const BY_COUNTRY_ALIAS = new Map<string, string>();
const GLOBAL_ALIAS = new Map<string, string>();

(function buildLocalityTables(): void {
  const globalCandidates = new Map<string, Set<string>>();
  for (const [country, canonicalSlug, aliases] of CANONICAL_LOCALITIES) {
    const allForms = [canonicalSlug, ...aliases];
    for (const form of allForms) {
      const folded = foldVietnameseText(form);
      const stripped = stripAdminWrappers(folded);
      const probes = new Set([
        folded,
        stripped,
        folded.replace(/\s+/g, ""),
        stripped.replace(/\s+/g, ""),
      ]);
      for (const probe of probes) {
        if (!probe) continue;
        BY_COUNTRY_ALIAS.set(`${country}:${probe}`, canonicalSlug);
        let bucket = globalCandidates.get(probe);
        if (!bucket) {
          bucket = new Set<string>();
          globalCandidates.set(probe, bucket);
        }
        bucket.add(canonicalSlug);
      }
    }
  }
  for (const [alias, slugs] of globalCandidates.entries()) {
    if (slugs.size === 1) {
      GLOBAL_ALIAS.set(alias, Array.from(slugs)[0]!);
    }
  }
})();

export function resolveCanonicalCityKey(
  rawCity: string,
  countryCode?: string | null
): string {
  const folded = foldVietnameseText(rawCity);
  if (!folded) {
    return "";
  }
  const stripped = stripAdminWrappers(folded);
  const cc =
    typeof countryCode === "string" && countryCode.trim().length > 0
      ? countryCode.trim().toUpperCase()
      : null;

  const probes = [
    folded,
    stripped,
    folded.replace(/\s+/g, ""),
    stripped.replace(/\s+/g, ""),
  ];
  if (cc && cc !== "XX") {
    for (const probe of probes) {
      const hit = BY_COUNTRY_ALIAS.get(`${cc}:${probe}`);
      if (hit !== undefined) {
        return hit;
      }
    }
  }
  for (const probe of probes) {
    const hit = GLOBAL_ALIAS.get(probe);
    if (hit !== undefined) {
      return hit;
    }
  }
  return (stripped || folded).replace(/\s+/g, "-");
}

export function localitiesMatch(
  cityA: string,
  countryA: string | null | undefined,
  cityB: string,
  countryB: string | null | undefined
): boolean {
  const ccA =
    typeof countryA === "string" && countryA.trim().length > 0 ? countryA.trim().toUpperCase() : null;
  const ccB =
    typeof countryB === "string" && countryB.trim().length > 0 ? countryB.trim().toUpperCase() : null;
  if (ccA && ccB && ccA !== "XX" && ccB !== "XX" && ccA !== ccB) {
    return false;
  }
  const keyA = resolveCanonicalCityKey(cityA, ccA);
  const keyB = resolveCanonicalCityKey(cityB, ccB);
  return keyA.length > 0 && keyA === keyB;
}

// ---------------------------------------------------------------------------
// Coordinate parsing & 3-step 100m deduplication (mirrors backend `deduplication.py`)
// ---------------------------------------------------------------------------

/**
 * Parses WGS-84 coordinates from either JSON numbers or backend canonical decimal strings
 * (e.g. `"35.7148"` from `StoredPlace.to_sync_dto()`).
 */
export function parseWireCoordinate(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) {
    return value;
  }
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (!trimmed) {
      return null;
    }
    const parsed = Number(trimmed);
    if (Number.isFinite(parsed)) {
      return parsed;
    }
  }
  return null;
}

export function haversineDistanceMetersExact(
  lat1: number,
  lon1: number,
  lat2: number,
  lon2: number
): number {
  const toRad = (deg: number) => (deg * Math.PI) / 180;
  const dPhi = toRad(lat2 - lat1);
  const dLam = toRad(lon2 - lon1);
  const phi1 = toRad(lat1);
  const phi2 = toRad(lat2);
  const sinPhi = Math.sin(dPhi / 2);
  const sinLam = Math.sin(dLam / 2);
  const a = sinPhi * sinPhi + Math.cos(phi1) * Math.cos(phi2) * sinLam * sinLam;
  const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(Math.max(0, 1 - a)));
  return 6_371_008.8 * c;
}

function lcsLengthRatio(a: string, b: string): number {
  const m = a.length;
  const n = b.length;
  if (m === 0 && n === 0) return 1.0;
  if (m === 0 || n === 0) return 0.0;
  // Cap DP size for safety on huge strings
  if (m * n > 10_000) {
    const setA = new Set(a.split(""));
    const setB = new Set(b.split(""));
    let inter = 0;
    for (const ch of setA) {
      if (setB.has(ch)) inter += 1;
    }
    return (2 * inter) / (setA.size + setB.size);
  }
  let prev = new Array<number>(n + 1).fill(0);
  let curr = new Array<number>(n + 1).fill(0);
  for (let i = 1; i <= m; i += 1) {
    for (let j = 1; j <= n; j += 1) {
      if (a[i - 1] === b[j - 1]) {
        curr[j] = prev[j - 1]! + 1;
      } else {
        curr[j] = Math.max(prev[j]!, curr[j - 1]!);
      }
    }
    const tmp = prev;
    prev = curr;
    curr = tmp;
    curr.fill(0);
  }
  return (2 * prev[n]!) / (m + n);
}

export function computeNameSimilarity(nameA: string, nameB: string): number {
  const fa = foldVietnameseText(nameA);
  const fb = foldVietnameseText(nameB);
  if (!fa || !fb) {
    return 0.0;
  }
  if (fa === fb) {
    return 1.0;
  }
  const seqRatio = lcsLengthRatio(fa, fb);
  const tokensA = new Set(fa.split(" "));
  const tokensB = new Set(fb.split(" "));
  const union = new Set([...tokensA, ...tokensB]);
  let intersection = 0;
  for (const tok of tokensA) {
    if (tokensB.has(tok)) intersection += 1;
  }
  const jaccard = union.size > 0 ? intersection / union.size : 0.0;
  const shorter = fa.length <= fb.length ? fa : fb;
  const longer = fa.length <= fb.length ? fb : fa;
  const containmentBonus = shorter.length >= 4 && longer.includes(shorter) ? 0.85 : 0.0;
  return Math.max(seqRatio, jaccard, containmentBonus);
}

function normalizeSourceType(raw: unknown): DuplicateCandidateResponseDto["source_type"] {
  const s = String(raw ?? "MANUAL_USER");
  if (
    s === "PROVIDER_GEOAPIFY" ||
    s === "PROVIDER_PHOTON" ||
    s === "PROVIDER_NOMINATIM" ||
    s === "MANUAL_OVERRIDE"
  ) {
    return s;
  }
  return "MANUAL_USER";
}

export function findLocalDuplicateCandidates(params: {
  readonly displayName: string;
  readonly nativeName?: string | null;
  readonly city: string;
  readonly countryCode?: string | null;
  readonly latitude: number | null;
  readonly longitude: number | null;
  readonly sourceType?: string;
  readonly sourceRef?: string | null;
  readonly cachedPlaces: readonly { readonly id: string; readonly data: Record<string, unknown> }[];
}): DuplicateCandidateResponseDto[] {
  const byId = new Map<string, DuplicateCandidateResponseDto>();
  const targetSourceType = params.sourceType ?? "MANUAL_USER";
  const targetSourceRef = params.sourceRef ?? null;

  const bestNameSim = (cachedData: Record<string, unknown>): number => {
    const cands = [params.displayName, ...(params.nativeName ? [params.nativeName] : [])];
    const existingDisplay = String(cachedData.display_name ?? "");
    const existingNative =
      typeof cachedData.native_name === "string" && cachedData.native_name.trim().length > 0
        ? cachedData.native_name
        : null;
    const existings = [existingDisplay, ...(existingNative ? [existingNative] : [])];
    let best = 0;
    for (const c of cands) {
      for (const e of existings) {
        const s = computeNameSimilarity(c, e);
        if (s > best) best = s;
      }
    }
    return best;
  };

  // Step 1: Exact (source_type, source_ref) for provider candidates
  if (targetSourceRef && targetSourceType !== "MANUAL_USER") {
    for (const cached of params.cachedPlaces) {
      if (
        cached.data.source_type === targetSourceType &&
        cached.data.source_ref === targetSourceRef
      ) {
        const cLat = parseWireCoordinate(cached.data.latitude);
        const cLon = parseWireCoordinate(cached.data.longitude);
        const dist =
          params.latitude !== null &&
          params.longitude !== null &&
          cLat !== null &&
          cLon !== null
            ? haversineDistanceMetersExact(params.latitude, params.longitude, cLat, cLon)
            : null;
        byId.set(cached.id, {
          place_id: cached.id,
          display_name: String(cached.data.display_name ?? ""),
          city: String(cached.data.city ?? ""),
          country_code: String(cached.data.country_code ?? ""),
          distance_meters: dist,
          match_reason: "EXACT_PROVIDER_ID",
          name_similarity: Math.max(bestNameSim(cached.data), 1.0),
          is_verified: Boolean(cached.data.is_verified),
          source_type: normalizeSourceType(cached.data.source_type),
          latitude: cLat,
          longitude: cLon,
        });
      }
    }
  }

  // Step 2: Spatial <= 100.0m + fuzzy name similarity >= 0.72 (ONLY when input has coords)
  if (params.latitude !== null && params.longitude !== null) {
    for (const cached of params.cachedPlaces) {
      if (byId.has(cached.id)) continue;
      const cLat = parseWireCoordinate(cached.data.latitude);
      const cLon = parseWireCoordinate(cached.data.longitude);
      if (cLat === null || cLon === null) continue;
      const dist = haversineDistanceMetersExact(params.latitude, params.longitude, cLat, cLon);
      if (dist > 100.0 + 1e-6) continue;
      const sim = bestNameSim(cached.data);
      if (sim < 0.72) continue;
      byId.set(cached.id, {
        place_id: cached.id,
        display_name: String(cached.data.display_name ?? ""),
        city: String(cached.data.city ?? ""),
        country_code: String(cached.data.country_code ?? ""),
        distance_meters: dist,
        match_reason: "PROXIMITY_AND_NAME",
        name_similarity: sim,
        is_verified: Boolean(cached.data.is_verified),
        source_type: normalizeSourceType(cached.data.source_type),
        latitude: cLat,
        longitude: cLon,
      });
    }
  }

  // Step 3: Coordinate-free fallback strictly scoped to same canonical locality (city_key + country)
  if (params.latitude === null || params.longitude === null) {
    const targetCc =
      typeof params.countryCode === "string" && params.countryCode.trim().length > 0
        ? params.countryCode.trim().toUpperCase()
        : null;
    const targetCityKey = resolveCanonicalCityKey(params.city, targetCc);
    const targetFolded = foldVietnameseText(params.displayName);

    for (const cached of params.cachedPlaces) {
      if (byId.has(cached.id)) continue;
      const cachedCc =
        typeof cached.data.country_code === "string" && cached.data.country_code.trim().length > 0
          ? cached.data.country_code.trim().toUpperCase()
          : null;
      if (
        targetCc &&
        targetCc !== "XX" &&
        cachedCc &&
        cachedCc !== "XX" &&
        cachedCc !== targetCc
      ) {
        continue;
      }
      const cachedCityRaw =
        typeof cached.data.city_key === "string" && cached.data.city_key.trim().length > 0
          ? cached.data.city_key
          : String(cached.data.city ?? "");
      const cachedCityKey = resolveCanonicalCityKey(cachedCityRaw, cachedCc);
      if (!targetCityKey || cachedCityKey !== targetCityKey) {
        continue;
      }
      const cachedFolded =
        typeof cached.data.normalized_name === "string" && cached.data.normalized_name.trim().length > 0
          ? cached.data.normalized_name.trim()
          : foldVietnameseText(String(cached.data.display_name ?? ""));
      const sim = bestNameSim(cached.data);
      if (cachedFolded === targetFolded || sim >= 0.9) {
        byId.set(cached.id, {
          place_id: cached.id,
          display_name: String(cached.data.display_name ?? ""),
          city: String(cached.data.city ?? ""),
          country_code: String(cached.data.country_code ?? ""),
          distance_meters: null,
          match_reason: "SAME_CITY_AND_NAME",
          name_similarity: sim,
          is_verified: Boolean(cached.data.is_verified),
          source_type: normalizeSourceType(cached.data.source_type),
          latitude: parseWireCoordinate(cached.data.latitude),
          longitude: parseWireCoordinate(cached.data.longitude),
        });
      }
    }
  }

  return Array.from(byId.values()).sort((a, b) => {
    const rank = (r: string) =>
      r === "EXACT_PROVIDER_ID" ? 0 : r === "PROXIMITY_AND_NAME" ? 1 : 2;
    const ra = rank(a.match_reason);
    const rb = rank(b.match_reason);
    if (ra !== rb) return ra - rb;
    const da = a.distance_meters ?? 1e9;
    const db = b.distance_meters ?? 1e9;
    if (da !== db) return da - db;
    if (a.name_similarity !== b.name_similarity) return b.name_similarity - a.name_similarity;
    return a.place_id.localeCompare(b.place_id);
  });
}

// ---------------------------------------------------------------------------
// Authoritative TripPlan & TripBudget Wire DTO Normalizers
// ---------------------------------------------------------------------------

function asRec(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

function asInt(value: unknown, fallback = 0): number {
  return typeof value === "number" && Number.isInteger(value) ? value : fallback;
}

function asNullableInt(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) ? value : null;
}

export interface NormalizedPlanLeg {
  readonly legKey: string;
  readonly position: number;
  readonly cityCode: string;
  readonly countryCode: string;
  readonly timezone: string;
  readonly startDay: number;
  readonly endDay: number;
  readonly nights: number;
  readonly started: boolean;
  readonly estimatedMinor: string | null;
}

export interface NormalizedInterLegTransit {
  readonly transitKey: string;
  readonly position: number;
  readonly fromLegKey: string;
  readonly toLegKey: string;
  readonly status: string;
  readonly options: readonly Record<string, unknown>[];
  readonly selectedOptionId: string | null;
  readonly overnightKind: string;
  readonly overnightNights: number;
  readonly departureDay: number | null;
  readonly departureMinuteOfDay: number | null;
  readonly estimatedMinor: string | null;
  readonly estimatedDurationMinutes: number | null;
  readonly includedInMainTicket: boolean;
  readonly raw: Record<string, unknown>;
}

export interface NormalizedBoundaryTransit {
  readonly boundaryKey: string;
  readonly boundaryKind: string;
  readonly fromLocationCode: string;
  readonly toLocationCode: string;
  readonly legKey: string;
  readonly status: string;
  readonly departureDay: number | null;
}

export interface NormalizedPlanDayTrip {
  readonly dayTripKey: string;
  readonly baseLegKey: string;
  readonly cityCode: string;
  readonly countryCode: string;
  readonly scheduledDay: number | null;
  readonly returnMinuteOfDay: number | null;
  readonly placeIds: readonly string[];
  readonly estimatedMinor: string | null;
  readonly notes: string;
}

export interface NormalizedNeedsReviewEntry {
  readonly entryKey: string;
  readonly sourceKind: string;
  readonly sourceId: string;
  readonly reason: string;
  readonly originalTargetId: string;
  readonly resolutionStatus: string;
}

export interface NormalizedTripPlanWire {
  readonly planId: string;
  readonly planRevision: number;
  readonly totalDays: number;
  readonly expectedTravelers: number;
  readonly timeBasis: string;
  readonly tripStartDate: string | null;
  readonly legs: readonly NormalizedPlanLeg[];
  readonly interLegTransits: readonly NormalizedInterLegTransit[];
  readonly boundaryTransits: readonly NormalizedBoundaryTransit[];
  readonly dayTrips: readonly NormalizedPlanDayTrip[];
  readonly openNeedsReview: readonly NormalizedNeedsReviewEntry[];
}

export interface TripCalendarBoundsContext {
  readonly startAtUtc?: string | null;
  readonly endAtUtc?: string | null;
  readonly startTimezone?: string | null;
}

function formatUtcIsoToLocalCalendarDate(
  utcIso: string,
  timeZone: string | null | undefined
): string | null {
  const parsed = new Date(utcIso);
  if (Number.isNaN(parsed.getTime())) {
    return null;
  }
  const tz = typeof timeZone === "string" && timeZone.trim().length > 0 ? timeZone.trim() : "UTC";
  try {
    const parts = new Intl.DateTimeFormat("en-US", {
      timeZone: tz,
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    }).formatToParts(parsed);
    const y = parts.find((p) => p.type === "year")?.value;
    const m = parts.find((p) => p.type === "month")?.value;
    const d = parts.find((p) => p.type === "day")?.value;
    if (y && m && d) {
      return `${y}-${m}-${d}`;
    }
  } catch {
    // Fall back to UTC date slice when runtime lacks the requested IANA zone
  }
  return utcIso.slice(0, 10);
}

export function normalizeTripPlanWire(
  wire: Readonly<Record<string, unknown>>,
  tripBounds?: TripCalendarBoundsContext | null
): NormalizedTripPlanWire {
  const rawLegs = Array.isArray(wire.legs) ? wire.legs.map(asRec) : [];
  const legs: NormalizedPlanLeg[] = [...rawLegs]
    .sort((a, b) => asInt(a.position, 0) - asInt(b.position, 0))
    .map((leg, idx) => {
      const nights = asInt(leg.nights, 0);
      const startDay = asInt(leg.start_day, idx + 1);
      const endDay = asInt(leg.end_day, startDay + nights);
      return {
        legKey: String(leg.leg_key ?? leg.leg_id ?? `leg-${idx + 1}`),
        position: asInt(leg.position, idx),
        cityCode: String(leg.city_code ?? ""),
        countryCode: String(leg.country_code ?? ""),
        timezone: String(leg.timezone ?? "UTC"),
        startDay,
        endDay,
        nights,
        started: Boolean(leg.started),
        estimatedMinor:
          typeof leg.estimated_minor === "string"
            ? leg.estimated_minor
            : typeof leg.estimated_minor === "number"
              ? String(leg.estimated_minor)
              : null,
      };
    });

  const rawTransits = Array.isArray(wire.inter_leg_transits)
    ? wire.inter_leg_transits.map(asRec)
    : [];
  const interLegTransits: NormalizedInterLegTransit[] = [...rawTransits]
    .sort((a, b) => asInt(a.position, 0) - asInt(b.position, 0))
    .map((tr, idx) => ({
      transitKey: String(tr.transit_key ?? tr.transit_id ?? `tr-${idx + 1}`),
      position: asInt(tr.position, idx),
      fromLegKey: String(
        tr.from_leg_key ?? tr.from_leg_id ?? tr.from_stop_key ?? tr.from_stop_id ?? ""
      ),
      toLegKey: String(tr.to_leg_key ?? tr.to_leg_id ?? tr.to_stop_key ?? tr.to_stop_id ?? ""),
      status: String(tr.status ?? "UNSPECIFIED"),
      options: Array.isArray(tr.options) ? tr.options.map(asRec) : [],
      selectedOptionId:
        typeof tr.selected_option_id === "string" ? tr.selected_option_id : null,
      overnightKind: String(tr.overnight_kind ?? "NONE"),
      overnightNights: asInt(tr.overnight_nights, 0),
      departureDay: asNullableInt(tr.departure_day),
      departureMinuteOfDay: asNullableInt(tr.departure_minute_of_day),
      estimatedMinor:
        typeof tr.estimated_minor === "string"
          ? tr.estimated_minor
          : typeof tr.estimated_minor === "number"
            ? String(tr.estimated_minor)
            : null,
      estimatedDurationMinutes: asNullableInt(tr.estimated_duration_minutes),
      includedInMainTicket: Boolean(tr.included_in_main_ticket),
      raw: tr,
    }));

  const rawBoundaries = Array.isArray(wire.boundary_transits)
    ? wire.boundary_transits.map(asRec)
    : [];
  const boundaryTransits: NormalizedBoundaryTransit[] = rawBoundaries.map((bt, idx) => ({
    boundaryKey: String(bt.boundary_key ?? bt.boundary_transit_id ?? `bt-${idx + 1}`),
    boundaryKind: String(bt.boundary_kind ?? "START"),
    fromLocationCode: String(bt.from_location_code ?? ""),
    toLocationCode: String(bt.to_location_code ?? ""),
    legKey: String(bt.leg_key ?? bt.leg_id ?? ""),
    status: String(bt.status ?? "UNSPECIFIED"),
    departureDay: asNullableInt(bt.departure_day),
  }));

  const rawDayTrips = Array.isArray(wire.day_trips) ? wire.day_trips.map(asRec) : [];
  const dayTrips: NormalizedPlanDayTrip[] = rawDayTrips.map((dt, idx) => ({
    dayTripKey: String(dt.day_trip_key ?? dt.day_trip_id ?? `dt-${idx + 1}`),
    baseLegKey: String(dt.base_leg_key ?? dt.base_leg_id ?? dt.base_stop_key ?? dt.base_stop_id ?? ""),
    cityCode: String(dt.city_code ?? ""),
    countryCode: String(dt.country_code ?? ""),
    scheduledDay: asNullableInt(dt.scheduled_day),
    returnMinuteOfDay: asNullableInt(dt.return_minute_of_day),
    placeIds: Array.isArray(dt.place_ids) ? dt.place_ids.map(String) : [],
    estimatedMinor:
      typeof dt.estimated_minor === "string"
        ? dt.estimated_minor
        : typeof dt.estimated_minor === "number"
          ? String(dt.estimated_minor)
          : null,
    notes: typeof dt.notes === "string" ? dt.notes : "",
  }));

  const rawNeedsReview = Array.isArray(wire.needs_review)
    ? wire.needs_review.map(asRec)
    : Array.isArray(wire.needs_review_entries)
      ? wire.needs_review_entries.map(asRec)
      : [];
  const openNeedsReview: NormalizedNeedsReviewEntry[] = rawNeedsReview
    .map((nr, idx) => ({
      entryKey: String(nr.entry_key ?? nr.entry_id ?? `nr-${idx + 1}`),
      sourceKind: String(nr.source_kind ?? "ITEM"),
      sourceId: String(nr.source_id ?? ""),
      reason: String(nr.reason ?? ""),
      originalTargetId: String(nr.original_target_id ?? ""),
      resolutionStatus: String(nr.resolution_status ?? "OPEN"),
    }))
    .filter((entry) => entry.resolutionStatus !== "RESOLVED");

  const rawMaterializedEvents = Array.isArray(wire.materialized_events)
    ? wire.materialized_events.map(asRec)
    : [];
  const hasPersistedCalendarBounds = Boolean(
    typeof tripBounds?.startAtUtc === "string" &&
      tripBounds.startAtUtc.trim().length > 0 &&
      typeof tripBounds?.endAtUtc === "string" &&
      tripBounds.endAtUtc.trim().length > 0
  );
  const hasConfirmedMaterializedEvents = rawMaterializedEvents.length > 0;
  const explicitBasis =
    typeof wire.time_basis === "string" && wire.time_basis.trim().length > 0
      ? wire.time_basis.trim()
      : null;

  let derivedTimeBasis: string;
  if (explicitBasis && explicitBasis !== "RELATIVE_DAY") {
    derivedTimeBasis = "FIXED_DATES";
  } else if (hasPersistedCalendarBounds || hasConfirmedMaterializedEvents) {
    derivedTimeBasis = "FIXED_DATES";
  } else {
    derivedTimeBasis = "RELATIVE_DAY";
  }

  let derivedStartDate: string | null =
    typeof wire.trip_start_date === "string" && wire.trip_start_date.trim().length > 0
      ? wire.trip_start_date.trim()
      : null;
  if (!derivedStartDate && hasPersistedCalendarBounds && tripBounds?.startAtUtc) {
    derivedStartDate = formatUtcIsoToLocalCalendarDate(
      tripBounds.startAtUtc,
      tripBounds.startTimezone
    );
  }
  if (!derivedStartDate && hasConfirmedMaterializedEvents) {
    const dayOneEvent = rawMaterializedEvents.find(
      (ev) => ev.day_index === 1 && typeof ev.local_date === "string"
    );
    if (dayOneEvent && typeof dayOneEvent.local_date === "string") {
      derivedStartDate = dayOneEvent.local_date;
    }
  }

  return {
    planId: String(wire.id ?? wire.plan_id ?? ""),
    planRevision: asInt(wire.plan_revision, 1),
    totalDays: asInt(wire.total_days, 1),
    expectedTravelers: Math.max(1, asInt(wire.expected_travelers, 1)),
    timeBasis: derivedTimeBasis,
    tripStartDate: derivedStartDate,
    legs,
    interLegTransits,
    boundaryTransits,
    dayTrips,
    openNeedsReview,
  };
}

export interface NormalizedBudgetEstimateItem {
  readonly estimateKey: string;
  readonly category: string;
  readonly convertedTripMinorStr: string;
  readonly includedInMainTicket: boolean;
  readonly isActive: boolean;
}

export interface NormalizedTripBudgetWire {
  readonly baselineStatus: "SET" | "UNSET";
  readonly initialTargetBudgetMinorStr: string | null;
  readonly forecastRevision: number;
  readonly authoritativeForecastMinorStr: string | null;
  readonly authoritativeActualMinorStr: string | null;
  readonly estimates: readonly NormalizedBudgetEstimateItem[];
}

function readMinorStr(value: unknown): string | null {
  if (typeof value === "string" && /^-?\d+$/.test(value.trim())) {
    return value.trim();
  }
  if (typeof value === "number" && Number.isInteger(value)) {
    return String(value);
  }
  return null;
}

export function computeConvertedMinorFromEstimateWire(
  item: Readonly<Record<string, unknown>>,
  tripCurrency: string
): string {
  const converted = readMinorStr(item.converted_trip_minor);
  if (converted !== null) {
    return converted;
  }
  const sourceMinor = readMinorStr(item.source_amount_minor);
  if (sourceMinor !== null) {
    const sourceCcy =
      typeof item.source_currency === "string" && item.source_currency.trim().length === 3
        ? item.source_currency.trim().toUpperCase()
        : tripCurrency;
    const fxObj = asRec(item.fx_snapshot);
    const rate = typeof fxObj.rate === "string" ? fxObj.rate : sourceCcy === tripCurrency ? "1" : null;
    if (rate !== null) {
      try {
        const roundingRaw = String(fxObj.rounding_mode ?? "ROUND_HALF_EVEN");
        const roundingMode: RoundingMode =
          roundingRaw === "ROUND_HALF_UP" || roundingRaw === "ROUND_DOWN"
            ? roundingRaw
            : "ROUND_HALF_EVEN";
        const money = createMoneyTs(BigInt(sourceMinor), sourceCcy);
        const snap = createFxSnapshotTs({
          snapshotId: String(fxObj.snapshot_key ?? fxObj.id ?? "fx-local"),
          baseCurrency: sourceCcy,
          quoteCurrency: tripCurrency,
          rate,
          roundingMode,
        });
        return convertMoneyTs(money, snap).converted.amountMinor.toString();
      } catch {
        return sourceMinor;
      }
    }
    return sourceMinor;
  }
  return (
    readMinorStr(item.amount_minor) ??
    readMinorStr(item.amount_minor_str) ??
    readMinorStr(item.estimated_minor) ??
    "0"
  );
}

export function normalizeTripBudgetWire(
  budgetData: Readonly<Record<string, unknown>>,
  tripCurrency: string
): NormalizedTripBudgetWire {
  const baselineStatus: "SET" | "UNSET" =
    budgetData.initial_target_budget_status === "SET" ? "SET" : "UNSET";
  const initialTargetBudgetMinorStr = readMinorStr(budgetData.initial_target_budget_minor);
  const forecastRevision = asInt(budgetData.forecast_revision, 1);

  const rawEstimates = Array.isArray(budgetData.estimates)
    ? budgetData.estimates.map(asRec)
    : Array.isArray(budgetData.estimate_items)
      ? budgetData.estimate_items.map(asRec)
      : [];

  const estimates: NormalizedBudgetEstimateItem[] = rawEstimates.map((item, idx) => ({
    estimateKey: String(
      item.estimate_key ?? item.estimate_id ?? item.item_key ?? `est-${idx + 1}`
    ),
    category: String(item.category ?? "OTHER"),
    convertedTripMinorStr: computeConvertedMinorFromEstimateWire(item, tripCurrency),
    includedInMainTicket: Boolean(item.included_in_main_ticket),
    isActive: item.is_active !== false,
  }));

  const authoritativeForecastMinorStr =
    readMinorStr(budgetData.current_forecast_total_minor) ??
    readMinorStr(budgetData.current_forecast_minor);
  const authoritativeActualMinorStr =
    readMinorStr(budgetData.actual_spending_total_minor) ??
    readMinorStr(budgetData.actual_spending_minor);

  return {
    baselineStatus,
    initialTargetBudgetMinorStr,
    forecastRevision,
    authoritativeForecastMinorStr,
    authoritativeActualMinorStr,
    estimates,
  };
}

/**
 * Formats backend `validate_opening_hours_json` objects (`is_24_7`, `note`, `weekday_text`,
 * `weekly`) as readable copy.
 */
export function formatOpeningHoursWire(value: unknown): string | null {
  if (!value) {
    return null;
  }
  if (typeof value === "string") {
    const trimmed = value.trim();
    return trimmed.length > 0 ? trimmed : null;
  }
  if (typeof value === "object" && !Array.isArray(value)) {
    const rec = value as Record<string, unknown>;
    if (rec.is_24_7 === true) {
      return typeof rec.note === "string" && rec.note.trim().length > 0
        ? `Open 24/7 (${rec.note.trim()})`
        : "Open 24/7";
    }
    if (typeof rec.note === "string" && rec.note.trim().length > 0) {
      return rec.note.trim();
    }
    if (Array.isArray(rec.weekday_text) && rec.weekday_text.length > 0) {
      return rec.weekday_text.map(String).join("; ");
    }
    if (rec.weekly && typeof rec.weekly === "object" && !Array.isArray(rec.weekly)) {
      const entries = Object.entries(rec.weekly as Record<string, unknown>)
        .map(([day, hours]) => `${day}: ${String(hours)}`)
        .join(", ");
      if (entries.length > 0) {
        return entries;
      }
    }
    if (typeof rec.summary === "string" && rec.summary.trim().length > 0) {
      return rec.summary.trim();
    }
    if (typeof rec.raw === "string" && rec.raw.trim().length > 0) {
      return rec.raw.trim();
    }
  }
  return null;
}

/**
 * Reads backend canonical `leg_assignments` map (`Record<leg_key, "UNSCHEDULED"|"SCHEDULED"|"SKIPPED">`)
 * as well as legacy array shape.
 */
export function hasScheduledLegAssignment(raw: unknown): boolean {
  if (!raw) {
    return false;
  }
  if (Array.isArray(raw)) {
    return raw.some((entry) => asRec(entry).status === "SCHEDULED");
  }
  if (typeof raw === "object") {
    return Object.values(raw as Record<string, unknown>).some((v) => v === "SCHEDULED");
  }
  return false;
}

/**
 * Resolves origin & destination WGS-84 coordinates for an inter-leg transit from actual local
 * SQLCipher `Place` records matching the origin & destination leg localities. Returns `null`
 * when either endpoint lacks valid coordinates so callers fail closed instead of inventing
 * hardcoded Tokyo-to-Kyoto coordinates.
 */
export function resolveTransitEndpointCoordinates(params: {
  readonly fromLeg: NormalizedPlanLeg | null;
  readonly toLeg: NormalizedPlanLeg | null;
  readonly places: readonly { readonly id: string; readonly data: Record<string, unknown> }[];
}): {
  readonly originLat: number;
  readonly originLon: number;
  readonly originLabel: string;
  readonly destLat: number;
  readonly destLon: number;
  readonly destLabel: string;
} | null {
  if (!params.fromLeg || !params.toLeg) {
    return null;
  }

  const findPointForLeg = (
    leg: NormalizedPlanLeg
  ): { readonly lat: number; readonly lon: number; readonly label: string } | null => {
    for (const place of params.places) {
      const lat = parseWireCoordinate(place.data.latitude);
      const lon = parseWireCoordinate(place.data.longitude);
      if (lat === null || lon === null) {
        continue;
      }
      const pCity = String(place.data.city_key ?? place.data.city ?? "");
      const pCountry =
        typeof place.data.country_code === "string" ? place.data.country_code : null;
      if (localitiesMatch(leg.cityCode, leg.countryCode, pCity, pCountry)) {
        return {
          lat,
          lon,
          label: String(place.data.display_name ?? leg.cityCode),
        };
      }
    }
    return null;
  };

  const origin = findPointForLeg(params.fromLeg);
  const dest = findPointForLeg(params.toLeg);
  if (!origin || !dest) {
    return null;
  }

  return {
    originLat: origin.lat,
    originLon: origin.lon,
    originLabel: origin.label,
    destLat: dest.lat,
    destLon: dest.lon,
    destLabel: dest.label,
  };
}
