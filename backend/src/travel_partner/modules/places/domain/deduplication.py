"""Pure-Python Vietnamese diacritic-insensitive normalization and 3-step 100m deduplication.

Implements `BR-03.5` and `ADR-008` §3.3 strictly within the caller's own account scope:
1. Exact `(source_type, source_ref)` provider ID match,
2. Spatial proximity `<= 100.0m` (PostGIS `ST_DWithin` or exact Haversine) + case- and
   Vietnamese-diacritic-insensitive fuzzy name similarity (`>= 0.72`),
3. Coordinate-free fallback on exact `(city_key, normalized_name)` match.
"""

from __future__ import annotations

import difflib
import math
import unicodedata
from collections.abc import Sequence

from travel_partner.modules.places.domain.entities import (
    DuplicateCandidate,
    PlaceSourceType,
    StoredPlace,
)
from travel_partner.modules.places.domain.locality import resolve_canonical_city_key

DUPLICATE_RADIUS_METERS = 100.0
DUPLICATE_NAME_SIMILARITY_THRESHOLD = 0.72
_EARTH_MEAN_RADIUS_METERS = 6_371_008.8


def fold_vietnamese_text(raw: str) -> str:
    """Fold Vietnamese diacritics (`đ/Đ -> d`, combining marks) while preserving non-Latin scripts.

    Examples:
    - `'Phở Thìn Bờ Hồ'` -> `'pho thin bo ho'`
    - `'Đà Lạt'` -> `'da lat'`
    - `'Chợ Bến Thành'` -> `'cho ben thanh'`
    - `'Basílica de la Sagrada Família'` -> `'basilica de la sagrada familia'`
    - `'京都市'` -> `'京都市'`
    """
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


def normalize_city_key(city: str, *, country_code: str | None = None) -> str:
    """Return canonical slug key for city-level Wishlist sharing across repeated-city legs."""
    return resolve_canonical_city_key(city, country_code=country_code)


def haversine_distance_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in meters on WGS-84 mean spherical Earth."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lam = math.radians(lon2 - lon1)
    sin_half_phi = math.sin(d_phi / 2.0)
    sin_half_lam = math.sin(d_lam / 2.0)
    a = sin_half_phi * sin_half_phi + math.cos(phi1) * math.cos(phi2) * sin_half_lam * sin_half_lam
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return _EARTH_MEAN_RADIUS_METERS * c


def compute_name_similarity(name_a: str, name_b: str) -> float:
    """Case- and Vietnamese-diacritic-insensitive fuzzy name similarity in `[0.0, 1.0]`."""
    fa = fold_vietnamese_text(name_a)
    fb = fold_vietnamese_text(name_b)
    if not fa or not fb:
        return 0.0
    if fa == fb:
        return 1.0

    seq_ratio = difflib.SequenceMatcher(None, fa, fb).ratio()
    tokens_a = set(fa.split())
    tokens_b = set(fb.split())
    union_len = len(tokens_a | tokens_b)
    jaccard = (len(tokens_a & tokens_b) / union_len) if union_len > 0 else 0.0

    shorter, longer = (fa, fb) if len(fa) <= len(fb) else (fb, fa)
    containment_bonus = 0.0
    if len(shorter) >= 4 and shorter in longer:
        # Strong prefix/substring match (e.g. "Cho Ben Thanh" vs "Cho Ben Thanh Market").
        containment_bonus = 0.85

    return max(seq_ratio, jaccard, containment_bonus)


def compute_place_name_similarity(
    *,
    candidate_display_name: str,
    candidate_native_name: str | None,
    existing_display_name: str,
    existing_native_name: str | None,
) -> float:
    """Return max fuzzy similarity across both display_name and optional native_name variants."""
    cand_names = [candidate_display_name]
    if candidate_native_name:
        cand_names.append(candidate_native_name)
    existing_names = [existing_display_name]
    if existing_native_name:
        existing_names.append(existing_native_name)

    best = 0.0
    for cn in cand_names:
        for en in existing_names:
            score = compute_name_similarity(cn, en)
            if score > best:
                best = score
    return best


def find_duplicate_candidates(
    *,
    display_name: str,
    native_name: str | None,
    city: str,
    country_code: str | None = None,
    latitude: float | None,
    longitude: float | None,
    source_type: PlaceSourceType,
    source_ref: str | None,
    exact_provider_matches: Sequence[StoredPlace],
    nearby_places: Sequence[tuple[StoredPlace, float]],
    same_city_name_matches: Sequence[StoredPlace] = (),
    radius_meters: float = DUPLICATE_RADIUS_METERS,
    similarity_threshold: float = DUPLICATE_NAME_SIMILARITY_THRESHOLD,
) -> list[DuplicateCandidate]:
    """Execute 3-step `BR-03.5` duplicate detection across owner-scoped candidate pools."""
    by_id: dict[str, DuplicateCandidate] = {}

    # Step 1: Exact `(source_type, source_ref)` match for provider-sourced snapshots.
    if source_ref is not None and source_type != "MANUAL_USER":
        for place in exact_provider_matches:
            if place.deleted_at is not None:
                continue
            dist: float | None = None
            if (
                latitude is not None
                and longitude is not None
                and place.latitude is not None
                and place.longitude is not None
            ):
                dist = haversine_distance_meters(
                    latitude, longitude, place.latitude, place.longitude
                )
            sim = compute_place_name_similarity(
                candidate_display_name=display_name,
                candidate_native_name=native_name,
                existing_display_name=place.display_name,
                existing_native_name=place.native_name,
            )
            by_id[str(place.id)] = DuplicateCandidate(
                place_id=place.id,
                display_name=place.display_name,
                native_name=place.native_name,
                city=place.city,
                country_code=place.country_code,
                latitude=place.latitude,
                longitude=place.longitude,
                source_type=place.source_type,
                is_verified=place.is_verified,
                distance_meters=dist,
                name_similarity=max(sim, 1.0),
                match_reason="EXACT_PROVIDER_ID",
            )

    # Step 2: Spatial <= 100m (PostGIS ST_DWithin / Haversine) + diacritic-insensitive name match.
    if latitude is not None and longitude is not None:
        for place, distance_m in nearby_places:
            if place.deleted_at is not None or str(place.id) in by_id:
                continue
            if distance_m > radius_meters + 1e-6:
                continue
            sim = compute_place_name_similarity(
                candidate_display_name=display_name,
                candidate_native_name=native_name,
                existing_display_name=place.display_name,
                existing_native_name=place.native_name,
            )
            if sim < similarity_threshold:
                continue
            by_id[str(place.id)] = DuplicateCandidate(
                place_id=place.id,
                display_name=place.display_name,
                native_name=place.native_name,
                city=place.city,
                country_code=place.country_code,
                latitude=place.latitude,
                longitude=place.longitude,
                source_type=place.source_type,
                is_verified=place.is_verified,
                distance_meters=distance_m,
                name_similarity=sim,
                match_reason="PROXIMITY_AND_NAME",
            )

    # Step 3: Coordinate-free fallback on exact `(city_key, normalized_name)`.
    if latitude is None or longitude is None:
        target_city_key = normalize_city_key(city, country_code=country_code)
        target_folded = fold_vietnamese_text(display_name)
        target_cc = country_code.strip().upper() if country_code and country_code.strip() else None
        for place in same_city_name_matches:
            if place.deleted_at is not None or str(place.id) in by_id:
                continue
            if (
                target_cc
                and target_cc != "XX"
                and place.country_code != "XX"
                and place.country_code != target_cc
            ):
                continue
            if place.city_key != target_city_key:
                continue
            sim = compute_place_name_similarity(
                candidate_display_name=display_name,
                candidate_native_name=native_name,
                existing_display_name=place.display_name,
                existing_native_name=place.native_name,
            )
            if place.normalized_name == target_folded or sim >= 0.90:
                by_id[str(place.id)] = DuplicateCandidate(
                    place_id=place.id,
                    display_name=place.display_name,
                    native_name=place.native_name,
                    city=place.city,
                    country_code=place.country_code,
                    latitude=place.latitude,
                    longitude=place.longitude,
                    source_type=place.source_type,
                    is_verified=place.is_verified,
                    distance_meters=None,
                    name_similarity=sim,
                    match_reason="SAME_CITY_AND_NAME",
                )

    def _sort_key(cand: DuplicateCandidate) -> tuple[int, float, float, str]:
        rank = (
            0
            if cand.match_reason == "EXACT_PROVIDER_ID"
            else (1 if cand.match_reason == "PROXIMITY_AND_NAME" else 2)
        )
        dist_val = cand.distance_meters if cand.distance_meters is not None else 1e9
        return (rank, dist_val, -cand.name_similarity, str(cand.place_id))

    return sorted(by_id.values(), key=_sort_key)
