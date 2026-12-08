"""Pure-Python canonical locality identity resolver across route codes and provider city names.

Unifies IATA/metropolitan route codes (`TYO`, `HAN`, `SGN`, `NYC`), English/Vietnamese/native
provider city names (`Tokyo`, `Hà Nội`, `Thành phố Hồ Chí Minh`, `京都市`), and administrative
prefixes/suffixes into one deterministic slug key used consistently across:
- `Place.city_key` and `TripWishlistItem.city_key`
- Coordinate-free 100m deduplication fallback (`Step 3`)
- `GET /api/v1/trips/{trip_id}/wishlist` leg/city/day-trip filtering
- `wishlist.upsert` assignment locality validation (`AC-03.9`)
- Leg/day-trip IANA timezone inheritance (`ADR-008` §3.2)
"""

from __future__ import annotations

import unicodedata

# Canonical locality entries: (country_code, canonical_slug, aliases...)
_CANONICAL_LOCALITIES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    # Vietnam (VN)
    ("VN", "hanoi", ("han", "hanoi", "ha noi", "ha-noi", "hanoi city")),
    (
        "VN",
        "ho-chi-minh",
        (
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
        ),
    ),
    ("VN", "da-nang", ("dad", "da nang", "danang")),
    ("VN", "hue", ("hui", "hue")),
    ("VN", "hoi-an", ("hoi", "hoi an", "hoian")),
    ("VN", "da-lat", ("dli", "da lat", "dalat")),
    ("VN", "nha-trang", ("cxr", "nha", "nha trang", "nhatrang", "cam ranh")),
    ("VN", "phu-quoc", ("pqc", "phu quoc", "phuquoc")),
    ("VN", "ha-long", ("vdo", "ha long", "halong", "ha long bay")),
    ("VN", "hai-phong", ("hph", "hai phong", "haiphong")),
    ("VN", "can-tho", ("vca", "can tho", "cantho")),
    ("VN", "vinh", ("vii", "vinh")),
    ("VN", "quy-nhon", ("uih", "quy nhon", "quynhon")),
    ("VN", "ninh-binh", ("ninh binh", "ninhbinh")),
    ("VN", "sa-pa", ("sa pa", "sapa")),
    ("VN", "vung-tau", ("vtg", "vung tau", "vungtau")),
    # Japan (JP)
    ("JP", "tokyo", ("tyo", "hnd", "nrt", "tokyo", "東京", "東京都")),
    ("JP", "kyoto", ("kyo", "uky", "kyoto", "京都", "京都市")),
    ("JP", "osaka", ("osa", "kix", "itm", "osaka", "大阪", "大阪市")),
    ("JP", "nikko", ("nikko", "日光", "日光市")),
    ("JP", "kamakura", ("kamakura", "鎌倉", "鎌倉市")),
    ("JP", "nara", ("nara", "奈良", "奈良市")),
    ("JP", "hakone", ("hakone", "箱根", "箱根町")),
    ("JP", "yokohama", ("yokohama", "横浜", "横浜市")),
    ("JP", "kobe", ("ukb", "kobe", "神戸", "神戸市")),
    ("JP", "nagoya", ("ngo", "nagoya", "名古屋", "名古屋市")),
    ("JP", "sapporo", ("spk", "cts", "okd", "sapporo", "札幌", "札幌市")),
    ("JP", "fukuoka", ("fuk", "fukuoka", "福岡", "福岡市")),
    ("JP", "hiroshima", ("hij", "hiroshima", "広島", "広島市")),
    ("JP", "naha", ("oka", "naha", "okinawa", "那覇", "那覇市", "沖縄")),
    ("JP", "kanazawa", ("kanazawa", "金沢", "金沢市")),
    ("JP", "sendai", ("sdj", "sendai", "仙台", "仙台市")),
    ("JP", "takayama", ("takayama", "高山", "高山市")),
    ("JP", "kawaguchiko", ("kawaguchiko", "fujikawaguchiko", "河口湖")),
    # Asia-Pacific
    ("SG", "singapore", ("sin", "singapore")),
    ("TH", "bangkok", ("bkk", "dmk", "bangkok", "krung thep")),
    ("TH", "chiang-mai", ("cnx", "chiang mai", "chiangmai")),
    ("TH", "phuket", ("hkt", "phuket")),
    ("TH", "krabi", ("kbv", "krabi")),
    ("KR", "seoul", ("sel", "icn", "gmp", "seoul", "서울", "서울특별시")),
    ("KR", "busan", ("pus", "busan", "pusan", "부산", "부산광역시")),
    ("KR", "jeju", ("cju", "jeju", "제주", "제주시")),
    ("TW", "taipei", ("tpe", "tsa", "taipei", "台北", "臺北", "台北市", "臺北市")),
    ("TW", "kaohsiung", ("khh", "kaohsiung", "高雄", "高雄市")),
    ("HK", "hong-kong", ("hkg", "hong kong", "hongkong", "香港")),
    ("MO", "macau", ("mfm", "macau", "macao", "澳門")),
    ("MY", "kuala-lumpur", ("kul", "kuala lumpur", "kualalumpur")),
    ("MY", "penang", ("pen", "penang", "george town")),
    ("ID", "bali", ("dps", "bali", "denpasar")),
    ("ID", "jakarta", ("jkt", "cgk", "jakarta")),
    ("PH", "manila", ("mnl", "manila")),
    ("PH", "cebu", ("ceb", "cebu")),
    ("KH", "siem-reap", ("rep", "sai", "siem reap", "siemreap")),
    ("KH", "phnom-penh", ("pnh", "phnom penh", "phnompenh")),
    ("LA", "luang-prabang", ("lpq", "luang prabang", "luangprabang")),
    ("LA", "vientiane", ("vte", "vientiane")),
    ("CN", "beijing", ("bjs", "pek", "pkx", "beijing", "北京", "北京市")),
    ("CN", "shanghai", ("sha", "pvg", "shanghai", "上海", "上海市")),
    ("CN", "guangzhou", ("can", "guangzhou", "广州", "广州市")),
    ("CN", "shenzhen", ("szx", "shenzhen", "深圳", "深圳市")),
    ("CN", "chengdu", ("ctu", "tfu", "chengdu", "成都", "成都市")),
    ("AU", "sydney", ("syd", "sydney")),
    ("AU", "melbourne", ("mel", "melbourne")),
    ("AU", "brisbane", ("bne", "brisbane")),
    ("NZ", "auckland", ("akl", "auckland")),
    ("NZ", "queenstown", ("zqn", "queenstown")),
    # Europe, Middle East & Americas
    ("GB", "london", ("lon", "lhr", "lgw", "stn", "ltn", "lcy", "london")),
    ("GB", "edinburgh", ("edi", "edinburgh")),
    ("GB", "manchester", ("man", "manchester")),
    ("FR", "paris", ("par", "cdg", "ory", "paris")),
    ("FR", "nice", ("nce", "nice")),
    ("FR", "lyon", ("lys", "lyon")),
    ("IT", "rome", ("rom", "fco", "cia", "rome", "roma")),
    ("IT", "milan", ("mil", "mxp", "lin", "milan", "milano")),
    ("IT", "venice", ("vce", "venice", "venezia")),
    ("IT", "florence", ("flr", "florence", "firenze")),
    ("IT", "naples", ("nap", "naples", "napoli")),
    ("ES", "barcelona", ("bcn", "barcelona")),
    ("ES", "madrid", ("mad", "madrid")),
    ("ES", "seville", ("svq", "seville", "sevilla")),
    ("NL", "amsterdam", ("ams", "amsterdam")),
    ("DE", "berlin", ("ber", "berlin")),
    ("DE", "munich", ("muc", "munich", "munchen")),
    ("DE", "frankfurt", ("fra", "frankfurt")),
    ("CH", "zurich", ("zrh", "zurich")),
    ("CH", "geneva", ("gva", "geneva", "geneve")),
    ("AT", "vienna", ("vie", "vienna", "wien")),
    ("CZ", "prague", ("prg", "prague", "praha")),
    ("PT", "lisbon", ("lis", "lisbon", "lisboa")),
    ("PT", "porto", ("opo", "porto")),
    ("GR", "athens", ("ath", "athens")),
    ("GR", "santorini", ("jtr", "santorini", "thira")),
    ("TR", "istanbul", ("ist", "saw", "istanbul")),
    ("AE", "dubai", ("dxb", "dubai")),
    ("AE", "abu-dhabi", ("auh", "abu dhabi", "abudhabi")),
    ("QA", "doha", ("doh", "doha")),
    ("US", "new-york", ("nyc", "jfk", "lga", "ewr", "new york", "new york city", "newyork")),
    ("US", "boston", ("bos", "boston")),
    ("US", "los-angeles", ("lax", "los angeles", "losangeles")),
    ("US", "san-francisco", ("sfo", "san francisco", "sanfrancisco")),
    ("US", "chicago", ("chi", "ord", "mdw", "chicago")),
    ("US", "seattle", ("sea", "seattle")),
    ("US", "miami", ("mia", "miami")),
    ("US", "las-vegas", ("las", "las vegas", "lasvegas")),
    ("US", "washington", ("was", "dca", "iad", "washington", "washington dc")),
    ("US", "honolulu", ("hnl", "honolulu")),
    ("CA", "toronto", ("yto", "yyz", "toronto")),
    ("CA", "vancouver", ("yvr", "vancouver")),
    ("CA", "montreal", ("ymq", "yul", "montreal")),
)

_LATIN_PREFIXES: tuple[str, ...] = ("thanh pho ", "tp ", "city of ")
_LATIN_SUFFIXES: tuple[str, ...] = (" city", " metropolis", " prefecture", " municipality")
_CJK_SUFFIXES: tuple[str, ...] = ("특별시", "광역시", "市", "都", "府", "県", "町")


def _fold_basic(raw: str) -> str:
    replaced = raw.replace("đ", "d").replace("Đ", "D")
    decomposed = unicodedata.normalize("NFKD", replaced)
    chars: list[str] = []
    for ch in decomposed:
        cat = unicodedata.category(ch)
        if cat == "Mn":
            continue
        if cat[0] in {"L", "N"}:
            chars.append(ch.lower())
        else:
            chars.append(" ")
    return " ".join("".join(chars).split())


def _strip_admin_wrappers(folded: str) -> str:
    cleaned = folded
    for prefix in _LATIN_PREFIXES:
        if cleaned.startswith(prefix) and len(cleaned) > len(prefix):
            cleaned = cleaned[len(prefix) :].strip()
    for suffix in _LATIN_SUFFIXES:
        if cleaned.endswith(suffix) and len(cleaned) > len(suffix):
            cleaned = cleaned[: -len(suffix)].strip()
    for suffix in _CJK_SUFFIXES:
        if cleaned.endswith(suffix) and len(cleaned) > len(suffix):
            cleaned = cleaned[: -len(suffix)].strip()
    return cleaned


def _build_lookup_tables() -> tuple[dict[tuple[str, str], str], dict[str, str]]:
    by_country_alias: dict[tuple[str, str], str] = {}
    global_candidates: dict[str, set[str]] = {}
    for country, canonical_slug, aliases in _CANONICAL_LOCALITIES:
        all_forms = (canonical_slug, *aliases)
        for form in all_forms:
            folded = _fold_basic(form)
            stripped = _strip_admin_wrappers(folded)
            for candidate in {folded, stripped, folded.replace(" ", ""), stripped.replace(" ", "")}:
                if not candidate:
                    continue
                by_country_alias[(country, candidate)] = canonical_slug
                global_candidates.setdefault(candidate, set()).add(canonical_slug)
    # Only include unambiguous aliases in the country-agnostic global lookup.
    global_alias = {
        alias: next(iter(slugs)) for alias, slugs in global_candidates.items() if len(slugs) == 1
    }
    return by_country_alias, global_alias


_BY_COUNTRY_ALIAS, _GLOBAL_ALIAS = _build_lookup_tables()


def resolve_canonical_city_key(
    raw_city: str,
    *,
    country_code: str | None = None,
) -> str:
    """Resolve a route code or Unicode city name to a deterministic canonical locality slug."""
    folded = _fold_basic(raw_city)
    if not folded:
        return ""
    stripped = _strip_admin_wrappers(folded)
    cc = country_code.strip().upper() if country_code and country_code.strip() else None

    probes = (folded, stripped, folded.replace(" ", ""), stripped.replace(" ", ""))
    if cc and cc != "XX":
        for probe in probes:
            hit = _BY_COUNTRY_ALIAS.get((cc, probe))
            if hit is not None:
                return hit

    for probe in probes:
        hit = _GLOBAL_ALIAS.get(probe)
        if hit is not None:
            return hit

    return "-".join(stripped.split()) if stripped else "-".join(folded.split())


def localities_match(
    city_a: str,
    country_a: str | None,
    city_b: str,
    country_b: str | None,
) -> bool:
    """Return True when two locality references identify the same city (and country if known)."""
    cc_a = country_a.strip().upper() if country_a and country_a.strip() else None
    cc_b = country_b.strip().upper() if country_b and country_b.strip() else None
    if cc_a and cc_b and cc_a != "XX" and cc_b != "XX" and cc_a != cc_b:
        return False
    key_a = resolve_canonical_city_key(city_a, country_code=cc_a)
    key_b = resolve_canonical_city_key(city_b, country_code=cc_b)
    return bool(key_a) and key_a == key_b
