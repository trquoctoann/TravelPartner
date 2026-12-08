"""Authoritative R1.1-B4 sync command handlers for Places and Trip Wishlist.

Pure application-layer orchestration (zero FastAPI/Pydantic/SQLAlchemy imports) executing inside
`SyncUnitOfWork` under `SELECT ... FROM public.trips WHERE id = :trip_id FOR UPDATE`.

Supports:
- `place.create_manual`: private `Unverified` manual Place with 3-step 100m deduplication +
  `confirm_duplicate_override` confirmation gate and optional leg/trip IANA timezone inheritance.
- `wishlist.upsert`: create or update a Trip Wishlist item (referencing an existing owned Place OR
  atomically saving a user-selected `place_snapshot` with 3-step 100m deduplication).
- `wishlist.override_hours`: update or clear trip-specific opening hours override.
- `wishlist.remove`: soft-delete tombstone preserving sync history (`tp_app` has no `DELETE`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from travel_partner.core.auth import Principal
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.places.application.ports import (
    DuplicatePlaceIdentifierError,
    DuplicateWishlistIdentifierError,
)
from travel_partner.modules.places.domain.deduplication import (
    DUPLICATE_RADIUS_METERS,
    find_duplicate_candidates,
    fold_vietnamese_text,
    normalize_city_key,
)
from travel_partner.modules.places.domain.entities import (
    VALID_LEG_ASSIGNMENT_STATUSES,
    VALID_PLACE_SOURCE_TYPES,
    VALID_WISHLIST_PRIORITIES,
    LegAssignmentStatus,
    PlaceSourceType,
    StoredPlace,
    StoredTripWishlistItem,
    WishlistPriority,
    format_coordinate_canonical,
    validate_country_code,
    validate_iana_timezone,
    validate_opening_hours_json,
    validate_optional_text,
    validate_place_name,
    validate_wgs84_coordinate,
)
from travel_partner.modules.places.domain.locality import localities_match
from travel_partner.modules.sync.application.ports import SyncIdempotentOutput, SyncUnitOfWork
from travel_partner.modules.sync.domain.entities import (
    AffectedEntityAck,
    SyncChangeType,
    SyncCommandType,
)
from travel_partner.modules.trips.domain.entities import Trip, format_utc_iso

B4_SYNC_COMMAND_TYPES: frozenset[SyncCommandType] = frozenset(
    {
        SyncCommandType.PLACE_CREATE_MANUAL,
        SyncCommandType.WISHLIST_UPSERT,
        SyncCommandType.WISHLIST_REMOVE,
        SyncCommandType.WISHLIST_OVERRIDE_HOURS,
    }
)

_MANUAL_PLACE_ATTRIBUTION = "User-entered place (Unverified)"


def _val_err(
    field: str,
    code: str,
    message: str,
    *,
    blocking_reasons: list[str] | None = None,
    duplicate_candidates: list[dict[str, Any]] | None = None,
) -> AppError:
    extensions: dict[str, Any] = {}
    if blocking_reasons:
        extensions["blocking_reasons"] = list(blocking_reasons)
    if duplicate_candidates is not None:
        extensions["duplicate_candidates"] = duplicate_candidates
    return AppError(
        code=ErrorCode.VALIDATION_ERROR,
        detail=message if blocking_reasons else "Request validation failed.",
        validation_issues=({"field": field, "code": code, "message": message},),
        extensions=extensions or None,
    )


def _reject_extra_keys(
    raw: Mapping[str, Any],
    allowed: frozenset[str],
    *,
    prefix: str = "body.payload",
) -> None:
    extras = sorted(str(k) for k in raw if k not in allowed)
    if extras:
        raise _val_err(
            f"{prefix}.{extras[0]}",
            "extra_forbidden",
            "Unexpected field is not permitted.",
        )


def _parse_uuid(raw: object, *, field: str) -> str:
    if not isinstance(raw, str):
        raise _val_err(field, "uuid_parsing", "Value must be a valid UUID.")
    try:
        return str(UUID(raw.strip()))
    except ValueError as exc:
        raise _val_err(field, "uuid_parsing", "Value must be a valid UUID.") from exc


def _parse_bool(raw: object, *, field: str) -> bool:
    if not isinstance(raw, bool):
        raise _val_err(field, "bool_type", "Value must be a boolean.")
    return raw


def _parse_optional_iso_datetime(raw: object, *, field: str) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise _val_err(field, "datetime_parsing", "Value must be an ISO-8601 UTC timestamp.")
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError as exc:
        raise _val_err(
            field, "datetime_parsing", "Value must be an ISO-8601 UTC timestamp."
        ) from exc
    if dt.tzinfo is None:
        raise _val_err(field, "datetime_parsing", "Timestamp must include a timezone offset.")
    return format_utc_iso(dt.astimezone(UTC))


def _parse_coordinate_pair(
    raw: Mapping[str, Any],
    *,
    prefix: str,
    required: bool,
) -> tuple[str | None, str | None]:
    raw_lat = raw.get("latitude")
    raw_lon = raw.get("longitude")
    if (raw_lat is None) != (raw_lon is None):
        raise _val_err(
            f"{prefix}.latitude",
            "value_error",
            "Both latitude and longitude must be provided together or both omitted.",
        )
    if raw_lat is None or raw_lon is None:
        if required:
            raise _val_err(
                f"{prefix}.latitude",
                "missing",
                "Provider place snapshots require valid WGS-84 latitude and longitude.",
            )
        return None, None
    lat_val = validate_wgs84_coordinate(
        raw_lat, field=f"{prefix}.latitude", min_value=-90.0, max_value=90.0
    )
    lon_val = validate_wgs84_coordinate(
        raw_lon, field=f"{prefix}.longitude", min_value=-180.0, max_value=180.0
    )
    return format_coordinate_canonical(lat_val), format_coordinate_canonical(lon_val)


def _parse_leg_assignments(raw: object, *, field: str) -> dict[str, LegAssignmentStatus]:
    if not isinstance(raw, Mapping):
        raise _val_err(field, "dict_type", "leg_assignments must be an object mapping leg_key.")
    if len(raw) > 60:
        raise _val_err(field, "value_error", "leg_assignments exceeds 60 entries.")
    out: dict[str, LegAssignmentStatus] = {}
    for raw_k, raw_v in sorted(raw.items(), key=lambda pair: str(pair[0])):
        if not isinstance(raw_k, str):
            raise _val_err(field, "string_type", "leg_assignments keys must be strings.")
        key = raw_k.strip()
        if not key or len(key) > 64 or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in key):
            raise _val_err(
                f"{field}.{raw_k}",
                "value_error",
                "leg_key must be a non-empty string up to 64 characters.",
            )
        if not isinstance(raw_v, str) or raw_v.strip().upper() not in VALID_LEG_ASSIGNMENT_STATUSES:
            raise _val_err(
                f"{field}.{key}",
                "literal_error",
                "leg assignment status must be UNSCHEDULED, SCHEDULED, or SKIPPED.",
            )
        out[key] = cast(LegAssignmentStatus, raw_v.strip().upper())
    return out


def _validate_place_snapshot(
    raw: object,
    *,
    prefix: str,
) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise _val_err(prefix, "dict_type", "place_snapshot must be an object.")
    _reject_extra_keys(
        raw,
        frozenset(
            {
                "display_name",
                "native_name",
                "city",
                "country_code",
                "iana_timezone",
                "address",
                "category",
                "latitude",
                "longitude",
                "source_type",
                "source_ref",
                "attribution_text",
                "observed_at_utc",
                "expires_at_utc",
                "opening_hours",
                "notes",
            }
        ),
        prefix=prefix,
    )
    source_raw = raw.get("source_type")
    if (
        not isinstance(source_raw, str)
        or source_raw.strip().upper() not in VALID_PLACE_SOURCE_TYPES
    ):
        raise _val_err(
            f"{prefix}.source_type",
            "literal_error",
            "Unsupported place source_type.",
        )
    source_type = source_raw.strip().upper()
    is_manual = source_type == "MANUAL_USER"

    display_name = validate_place_name(
        raw.get("display_name"), field=f"{prefix}.display_name", max_len=200
    )
    native_name = validate_optional_text(
        raw.get("native_name"), field=f"{prefix}.native_name", max_len=200
    )
    city = validate_place_name(raw.get("city"), field=f"{prefix}.city", max_len=120)
    if not normalize_city_key(city):
        raise _val_err(
            f"{prefix}.city",
            "value_error",
            "City must contain at least one alphanumeric character.",
        )
    country_code = validate_country_code(raw.get("country_code"), field=f"{prefix}.country_code")

    raw_tz = raw.get("iana_timezone")
    iana_timezone = (
        validate_iana_timezone(raw_tz, field=f"{prefix}.iana_timezone")
        if raw_tz is not None and (not isinstance(raw_tz, str) or raw_tz.strip())
        else None
    )
    address = (
        validate_optional_text(raw.get("address"), field=f"{prefix}.address", max_len=400) or ""
    )
    category = (
        validate_optional_text(raw.get("category"), field=f"{prefix}.category", max_len=64)
        or "general"
    )
    lat_str, lon_str = _parse_coordinate_pair(
        raw,
        prefix=prefix,
        required=not is_manual,
    )

    raw_source_ref = validate_optional_text(
        raw.get("source_ref"), field=f"{prefix}.source_ref", max_len=128
    )
    if not is_manual and raw_source_ref is None:
        raise _val_err(
            f"{prefix}.source_ref",
            "missing",
            "Provider place snapshots require a non-empty source_ref.",
        )
    source_ref = None if is_manual else raw_source_ref

    raw_attr = validate_optional_text(
        raw.get("attribution_text"), field=f"{prefix}.attribution_text", max_len=240
    )
    if is_manual:
        attribution_text = _MANUAL_PLACE_ATTRIBUTION
    else:
        if raw_attr is None:
            raise _val_err(
                f"{prefix}.attribution_text",
                "missing",
                "Provider place snapshots require visible attribution_text.",
            )
        attribution_text = raw_attr

    observed_at = _parse_optional_iso_datetime(
        raw.get("observed_at_utc"), field=f"{prefix}.observed_at_utc"
    )
    expires_at = _parse_optional_iso_datetime(
        raw.get("expires_at_utc"), field=f"{prefix}.expires_at_utc"
    )
    opening_hours = validate_opening_hours_json(
        raw.get("opening_hours"), field=f"{prefix}.opening_hours"
    )
    notes = (
        validate_optional_text(
            raw.get("notes"), field=f"{prefix}.notes", max_len=2000, allow_newlines=True
        )
        or ""
    )
    if not fold_vietnamese_text(display_name):
        raise _val_err(
            f"{prefix}.display_name",
            "value_error",
            "Display name must contain at least one letter or digit.",
        )

    return {
        "display_name": display_name,
        "native_name": native_name,
        "city": city,
        "country_code": country_code,
        "iana_timezone": iana_timezone,
        "address": address,
        "category": category,
        "latitude": lat_str,
        "longitude": lon_str,
        "source_type": source_type,
        "source_ref": source_ref,
        "attribution_text": attribution_text,
        "observed_at_utc": observed_at,
        "expires_at_utc": expires_at,
        "opening_hours": opening_hours,
        "notes": notes,
    }


def validate_and_canonicalize_b4_command(
    *,
    command_type: SyncCommandType,
    entity_id: UUID,
    base_version: int | None,
    raw_payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate and canonicalize R1.1-B4 commands into JCS-safe dicts (zero floats)."""
    _ = entity_id

    if command_type == SyncCommandType.PLACE_CREATE_MANUAL:
        if base_version is not None and base_version != 0:
            raise _val_err(
                "body.base_version",
                "value_error",
                "place.create_manual must omit base_version or set it to 0.",
            )
        _reject_extra_keys(
            raw_payload,
            frozenset(
                {
                    "trip_id",
                    "display_name",
                    "native_name",
                    "city",
                    "country_code",
                    "iana_timezone",
                    "address",
                    "category",
                    "latitude",
                    "longitude",
                    "opening_hours",
                    "notes",
                    "confirm_duplicate_override",
                }
            ),
        )
        trip_id_str = _parse_uuid(raw_payload.get("trip_id"), field="body.payload.trip_id")
        display_name = validate_place_name(
            raw_payload.get("display_name"), field="body.payload.display_name", max_len=200
        )
        if not fold_vietnamese_text(display_name):
            raise _val_err(
                "body.payload.display_name",
                "value_error",
                "Display name must contain at least one letter or digit.",
            )
        native_name = validate_optional_text(
            raw_payload.get("native_name"), field="body.payload.native_name", max_len=200
        )
        city = validate_place_name(raw_payload.get("city"), field="body.payload.city", max_len=120)
        if not normalize_city_key(city):
            raise _val_err(
                "body.payload.city",
                "value_error",
                "City must contain at least one alphanumeric character.",
            )
        country_code = validate_country_code(
            raw_payload.get("country_code"), field="body.payload.country_code"
        )
        raw_tz = raw_payload.get("iana_timezone")
        iana_timezone = (
            validate_iana_timezone(raw_tz, field="body.payload.iana_timezone")
            if raw_tz is not None and (not isinstance(raw_tz, str) or raw_tz.strip())
            else None
        )
        address = (
            validate_optional_text(
                raw_payload.get("address"), field="body.payload.address", max_len=400
            )
            or ""
        )
        category = (
            validate_optional_text(
                raw_payload.get("category"), field="body.payload.category", max_len=64
            )
            or "general"
        )
        lat_str, lon_str = _parse_coordinate_pair(
            raw_payload, prefix="body.payload", required=False
        )
        opening_hours = validate_opening_hours_json(
            raw_payload.get("opening_hours"), field="body.payload.opening_hours"
        )
        notes = (
            validate_optional_text(
                raw_payload.get("notes"),
                field="body.payload.notes",
                max_len=2000,
                allow_newlines=True,
            )
            or ""
        )
        confirm_override = (
            _parse_bool(
                raw_payload["confirm_duplicate_override"],
                field="body.payload.confirm_duplicate_override",
            )
            if "confirm_duplicate_override" in raw_payload
            else False
        )
        return {
            "trip_id": trip_id_str,
            "display_name": display_name,
            "native_name": native_name,
            "city": city,
            "country_code": country_code,
            "iana_timezone": iana_timezone,
            "address": address,
            "category": category,
            "latitude": lat_str,
            "longitude": lon_str,
            "opening_hours": opening_hours,
            "notes": notes,
            "confirm_duplicate_override": confirm_override,
        }

    if command_type == SyncCommandType.WISHLIST_UPSERT:
        is_create = base_version is None or base_version == 0
        if not is_create and base_version is not None and base_version < 1:
            raise _val_err(
                "body.base_version",
                "greater_than_equal",
                "base_version must be null, 0, or >= 1.",
            )
        _reject_extra_keys(
            raw_payload,
            frozenset(
                {
                    "trip_id",
                    "place_id",
                    "place_snapshot",
                    "priority",
                    "leg_assignments",
                    "opening_hours_override",
                    "notes",
                    "confirm_duplicate_override",
                }
            ),
        )
        out: dict[str, Any] = {"base_version": base_version}
        if is_create:
            out["trip_id"] = _parse_uuid(raw_payload.get("trip_id"), field="body.payload.trip_id")
            out["place_id"] = _parse_uuid(
                raw_payload.get("place_id"), field="body.payload.place_id"
            )
            if "place_snapshot" in raw_payload and raw_payload["place_snapshot"] is not None:
                out["place_snapshot"] = _validate_place_snapshot(
                    raw_payload["place_snapshot"], prefix="body.payload.place_snapshot"
                )
            priority_raw = raw_payload.get("priority", "MUST_GO")
            if (
                not isinstance(priority_raw, str)
                or priority_raw.strip().upper() not in VALID_WISHLIST_PRIORITIES
            ):
                raise _val_err(
                    "body.payload.priority",
                    "literal_error",
                    "priority must be MUST_GO or BACKUP.",
                )
            out["priority"] = priority_raw.strip().upper()
            out["leg_assignments"] = (
                _parse_leg_assignments(
                    raw_payload["leg_assignments"], field="body.payload.leg_assignments"
                )
                if "leg_assignments" in raw_payload and raw_payload["leg_assignments"] is not None
                else {}
            )
            if "opening_hours_override" in raw_payload:
                out["opening_hours_override"] = validate_opening_hours_json(
                    raw_payload["opening_hours_override"],
                    field="body.payload.opening_hours_override",
                )
            out["notes"] = (
                validate_optional_text(
                    raw_payload.get("notes"),
                    field="body.payload.notes",
                    max_len=2000,
                    allow_newlines=True,
                )
                or ""
            )
            out["confirm_duplicate_override"] = (
                _parse_bool(
                    raw_payload["confirm_duplicate_override"],
                    field="body.payload.confirm_duplicate_override",
                )
                if "confirm_duplicate_override" in raw_payload
                else False
            )
            return out

        # Update mode (base_version >= 1): validate only explicitly supplied fields.
        if "place_snapshot" in raw_payload and raw_payload["place_snapshot"] is not None:
            raise _val_err(
                "body.payload.place_snapshot",
                "value_error",
                "place_snapshot is only supported when creating a new wishlist item.",
            )
        if "trip_id" in raw_payload and raw_payload["trip_id"] is not None:
            out["trip_id"] = _parse_uuid(raw_payload["trip_id"], field="body.payload.trip_id")
        if "place_id" in raw_payload and raw_payload["place_id"] is not None:
            out["place_id"] = _parse_uuid(raw_payload["place_id"], field="body.payload.place_id")
        if "priority" in raw_payload:
            p_raw = raw_payload["priority"]
            if not isinstance(p_raw, str) or p_raw.strip().upper() not in VALID_WISHLIST_PRIORITIES:
                raise _val_err(
                    "body.payload.priority",
                    "literal_error",
                    "priority must be MUST_GO or BACKUP.",
                )
            out["priority"] = p_raw.strip().upper()
        if "leg_assignments" in raw_payload:
            out["leg_assignments"] = _parse_leg_assignments(
                raw_payload["leg_assignments"], field="body.payload.leg_assignments"
            )
        if "opening_hours_override" in raw_payload:
            out["opening_hours_override"] = validate_opening_hours_json(
                raw_payload["opening_hours_override"],
                field="body.payload.opening_hours_override",
            )
        if "notes" in raw_payload:
            out["notes"] = (
                validate_optional_text(
                    raw_payload["notes"],
                    field="body.payload.notes",
                    max_len=2000,
                    allow_newlines=True,
                )
                or ""
            )
        if "confirm_duplicate_override" in raw_payload:
            out["confirm_duplicate_override"] = _parse_bool(
                raw_payload["confirm_duplicate_override"],
                field="body.payload.confirm_duplicate_override",
            )
        return out

    if command_type == SyncCommandType.WISHLIST_OVERRIDE_HOURS:
        if base_version is None or base_version < 1:
            raise _val_err(
                "body.base_version",
                "greater_than_equal",
                "base_version >= 1 is required for wishlist.override_hours.",
            )
        _reject_extra_keys(raw_payload, frozenset({"opening_hours_override"}))
        if "opening_hours_override" not in raw_payload:
            raise _val_err(
                "body.payload.opening_hours_override",
                "missing",
                "opening_hours_override field is required (object or null to clear).",
            )
        return {
            "base_version": base_version,
            "opening_hours_override": validate_opening_hours_json(
                raw_payload["opening_hours_override"],
                field="body.payload.opening_hours_override",
            ),
        }

    if command_type == SyncCommandType.WISHLIST_REMOVE:
        if base_version is None or base_version < 1:
            raise _val_err(
                "body.base_version",
                "greater_than_equal",
                "base_version >= 1 is required for wishlist.remove.",
            )
        _reject_extra_keys(raw_payload, frozenset())
        return {"base_version": base_version}

    raise _val_err("body.command_type", "literal_error", "Unsupported Places/Wishlist command.")


async def _resolve_effective_timezone(
    domain_uow: SyncUnitOfWork,
    *,
    trip: Trip,
    city: str,
    country_code: str,
    explicit_tz: str | None,
) -> str:
    """Resolve explicit IANA timezone or inherit via canonical locality from leg/day-trip/route."""
    if explicit_tz is not None:
        return explicit_tz
    plan = await domain_uow.itinerary.get_plan_by_trip_id(trip_id=trip.id)
    if plan is not None:
        legs_by_key = {leg.leg_key: leg for leg in plan.legs}
        for leg in plan.legs:
            if localities_match(city, country_code, leg.city_code, leg.country_code):
                return leg.timezone
        for dt in plan.day_trips:
            if localities_match(city, country_code, dt.city_code, dt.country_code):
                base_leg = legs_by_key.get(dt.base_leg_key)
                if base_leg is not None:
                    return base_leg.timezone
    else:
        routes = await domain_uow.exploration.list_routes_for_trip(
            trip_id=trip.id, include_deleted=False
        )
        # Prioritize anchor route when inheriting timezone during Exploring.
        ordered_routes = sorted(routes, key=lambda r: (0 if r.is_anchor else 1, str(r.id)))
        for route in ordered_routes:
            stops_by_key = {s.stop_key: s for s in route.main_stops}
            for stop in route.main_stops:
                if localities_match(city, country_code, stop.city_code, stop.country_code):
                    return stop.timezone
            for route_dt in route.day_trips:
                if localities_match(city, country_code, route_dt.city_code, route_dt.country_code):
                    base_stop = stops_by_key.get(route_dt.base_stop_key)
                    if base_stop is not None:
                        return base_stop.timezone
    if trip.start_timezone:
        return trip.start_timezone
    return "UTC"


async def _validate_wishlist_leg_assignments(
    domain_uow: SyncUnitOfWork,
    *,
    trip: Trip,
    place_city: str,
    place_country_code: str,
    leg_assignments: Mapping[str, LegAssignmentStatus],
) -> None:
    """Enforce AC-03.9 assignment target existence and city/Day-Trip locality alignment."""
    if not leg_assignments:
        return

    plan = await domain_uow.itinerary.get_plan_by_trip_id(trip_id=trip.id)
    if plan is None:
        raise _val_err(
            "body.payload.leg_assignments",
            "value_error",
            (
                "Cannot assign wishlist places to legs or day trips before the trip has an "
                "active plan."
            ),
            blocking_reasons=["TRIP_PLAN_REQUIRED_FOR_ASSIGNMENT"],
        )

    legs_by_key = {leg.leg_key: leg for leg in plan.legs}
    day_trips_by_key = {dt.day_trip_key: dt for dt in plan.day_trips}

    for target_key, status in sorted(leg_assignments.items()):
        if target_key in legs_by_key:
            leg = legs_by_key[target_key]
            if not localities_match(
                place_city, place_country_code, leg.city_code, leg.country_code
            ):
                if status == "SCHEDULED":
                    raise _val_err(
                        f"body.payload.leg_assignments.{target_key}",
                        "value_error",
                        (
                            "Cannot schedule an outside-city place onto this leg; select or "
                            "create a matching Day-Trip Destination first."
                        ),
                        blocking_reasons=["DAY_TRIP_DESTINATION_REQUIRED"],
                    )
                raise _val_err(
                    f"body.payload.leg_assignments.{target_key}",
                    "value_error",
                    (
                        "Target leg city does not match this place; leave leg_assignments empty "
                        "for an unscheduled wishlist candidate or target a matching leg or "
                        "Day-Trip Destination."
                    ),
                    blocking_reasons=["ASSIGNMENT_CITY_MISMATCH"],
                )
        elif target_key in day_trips_by_key:
            dt = day_trips_by_key[target_key]
            if not localities_match(place_city, place_country_code, dt.city_code, dt.country_code):
                raise _val_err(
                    f"body.payload.leg_assignments.{target_key}",
                    "value_error",
                    "Target Day-Trip Destination city does not match this place.",
                    blocking_reasons=["ASSIGNMENT_CITY_MISMATCH"],
                )
        else:
            raise _val_err(
                f"body.payload.leg_assignments.{target_key}",
                "value_error",
                "Assignment target does not match any active TripLeg or DayTripDestination.",
                blocking_reasons=["UNKNOWN_ASSIGNMENT_TARGET"],
            )


async def _check_and_gate_duplicates(
    domain_uow: SyncUnitOfWork,
    *,
    display_name: str,
    native_name: str | None,
    city: str,
    country_code: str,
    city_key: str,
    latitude: float | None,
    longitude: float | None,
    source_type: PlaceSourceType,
    source_ref: str | None,
    confirm_duplicate_override: bool,
    field: str,
) -> None:
    if confirm_duplicate_override:
        return

    exact_matches = (
        await domain_uow.places.find_places_by_source(
            source_type=source_type,
            source_ref=source_ref,
        )
        if source_ref is not None and source_type != "MANUAL_USER"
        else []
    )
    nearby = (
        await domain_uow.places.find_nearby_places(
            latitude=latitude,
            longitude=longitude,
            radius_meters=DUPLICATE_RADIUS_METERS,
        )
        if latitude is not None and longitude is not None
        else []
    )
    same_city = (
        await domain_uow.places.find_places_by_city_key(city_key=city_key)
        if latitude is None or longitude is None
        else []
    )
    duplicates = find_duplicate_candidates(
        display_name=display_name,
        native_name=native_name,
        city=city,
        country_code=country_code,
        latitude=latitude,
        longitude=longitude,
        source_type=source_type,
        source_ref=source_ref,
        exact_provider_matches=exact_matches,
        nearby_places=nearby,
        same_city_name_matches=same_city,
    )
    if duplicates:
        raise _val_err(
            field,
            "value_error",
            (
                "Potential duplicate place detected within 100m; reuse an existing saved place "
                "or resubmit with confirm_duplicate_override=true."
            ),
            blocking_reasons=["DUPLICATE_PLACE_DETECTED"],
            duplicate_candidates=[cand.to_wire_dict() for cand in duplicates],
        )


def _build_b4_idempotent_output(
    *,
    operation_id: str,
    primary_entity_type: str,
    primary_entity_id: UUID,
    trip: Trip,
    primary_version: int,
    primary_deleted_at: datetime | None,
    affected: list[AffectedEntityAck],
    now: datetime,
    status_code: int,
    ctx: Any,
) -> SyncIdempotentOutput:
    ctx.trip = trip
    ctx.affected_entities = affected
    highest_seq = max(item.change_seq for item in affected)
    return SyncIdempotentOutput(
        status_code=status_code,
        response_payload={
            "operation_id": operation_id,
            "entity_type": primary_entity_type,
            "entity_id": str(primary_entity_id),
            "trip_id": str(trip.id),
            "scope_id": trip.scope_id,
            "version": primary_version,
            "change_seq": highest_seq,
            "deleted_at": (
                format_utc_iso(primary_deleted_at) if primary_deleted_at is not None else None
            ),
            "applied_at": format_utc_iso(now),
            "affected_entities": [item.to_idempotency_metadata() for item in affected],
        },
    )


def _trip_deleted_conflict(trip: Trip, *, detail: str) -> AppError:
    return AppError(
        code=ErrorCode.VERSION_CONFLICT,
        detail=detail,
        extensions={
            "conflict_entity_type": "trip",
            "conflict_entity_id": str(trip.id),
            "server_version": trip.version,
            "server_snapshot": trip.to_tombstone_dto(),
        },
    )


def _wishlist_version_conflict(existing: StoredTripWishlistItem, *, detail: str) -> AppError:
    snap = (
        existing.to_tombstone_dto() if existing.deleted_at is not None else existing.to_sync_dto()
    )
    return AppError(
        code=ErrorCode.VERSION_CONFLICT,
        detail=detail,
        extensions={
            "conflict_entity_type": "wishlist_item",
            "conflict_entity_id": str(existing.id),
            "server_version": existing.version,
            "server_snapshot": snap,
        },
    )


async def execute_r1_1_b4_sync_command(
    *,
    domain_uow: SyncUnitOfWork,
    auth_principal: Principal,
    trip: Trip,
    command_type: SyncCommandType,
    entity_id: UUID,
    base_version: int | None,
    operation_id: str,
    device_id: str,
    canonical_payload: dict[str, Any],
    now: datetime,
    request_id: str | None,
    correlation_id: str | None,
    ctx: Any,
) -> SyncIdempotentOutput:
    """Execute one R1.1-B4 Places/Wishlist command under `trips FOR UPDATE`."""
    if trip.deleted_at is not None:
        raise _trip_deleted_conflict(
            trip, detail="Cannot mutate places or wishlist on a deleted trip."
        )

    if command_type == SyncCommandType.PLACE_CREATE_MANUAL:
        existing_place = await domain_uow.places.get_place_by_id(place_id=entity_id)
        if existing_place is not None:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Place already exists with this identifier.",
                extensions={
                    "conflict_entity_type": "place",
                    "conflict_entity_id": str(existing_place.id),
                    "server_version": existing_place.version,
                    "server_snapshot": existing_place.to_sync_dto(),
                },
            )

        display_name = str(canonical_payload["display_name"])
        native_name = (
            str(canonical_payload["native_name"])
            if canonical_payload.get("native_name") is not None
            else None
        )
        city = str(canonical_payload["city"])
        country_code = str(canonical_payload["country_code"])
        city_key = normalize_city_key(city, country_code=country_code)
        lat = (
            float(canonical_payload["latitude"])
            if canonical_payload.get("latitude") is not None
            else None
        )
        lon = (
            float(canonical_payload["longitude"])
            if canonical_payload.get("longitude") is not None
            else None
        )
        await _check_and_gate_duplicates(
            domain_uow,
            display_name=display_name,
            native_name=native_name,
            city=city,
            country_code=country_code,
            city_key=city_key,
            latitude=lat,
            longitude=lon,
            source_type="MANUAL_USER",
            source_ref=None,
            confirm_duplicate_override=bool(canonical_payload["confirm_duplicate_override"]),
            field="body.payload.display_name",
        )

        tz = await _resolve_effective_timezone(
            domain_uow,
            trip=trip,
            city=city,
            country_code=country_code,
            explicit_tz=(
                str(canonical_payload["iana_timezone"])
                if canonical_payload.get("iana_timezone") is not None
                else None
            ),
        )
        new_place = StoredPlace(
            id=entity_id,
            owner_account_id=trip.owner_account_id,
            display_name=display_name,
            native_name=native_name,
            normalized_name=fold_vietnamese_text(display_name),
            city=city,
            city_key=city_key,
            country_code=str(canonical_payload["country_code"]),
            iana_timezone=tz,
            address=str(canonical_payload["address"]),
            category=str(canonical_payload["category"]),
            latitude=lat,
            longitude=lon,
            source_type="MANUAL_USER",
            source_ref=None,
            attribution_text=_MANUAL_PLACE_ATTRIBUTION,
            is_verified=False,
            opening_hours=(
                dict(canonical_payload["opening_hours"])
                if canonical_payload.get("opening_hours") is not None
                else None
            ),
            observed_at_utc=now,
            expires_at_utc=None,
            notes=str(canonical_payload["notes"]),
            version=1,
            deleted_at=None,
            created_at=now,
            updated_at=now,
        )
        try:
            saved_place = await domain_uow.places.create_place(new_place)
        except DuplicatePlaceIdentifierError as exc:
            raise AppError(
                code=ErrorCode.VERSION_CONFLICT,
                detail="Target place identifier is unavailable.",
            ) from exc

        place_dto = saved_place.to_sync_dto()
        ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="place",
            entity_id=saved_place.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=saved_place.version,
            origin_operation_id=operation_id,
            payload_json=place_dto,
            occurred_at=now,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="place.create_manual",
            target_type="place",
            target_id=str(saved_place.id),
            before_version=None,
            after_version=saved_place.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={
                "device_id": device_id,
                "trip_id": str(trip.id),
                "source_type": saved_place.source_type,
                "duplicate_override": bool(canonical_payload["confirm_duplicate_override"]),
            },
        )
        return _build_b4_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="place",
            primary_entity_id=saved_place.id,
            trip=trip,
            primary_version=saved_place.version,
            primary_deleted_at=None,
            affected=[
                AffectedEntityAck(
                    entity_type="place",
                    entity_id=saved_place.id,
                    scope_id=trip.scope_id,
                    committed_version=saved_place.version,
                    change_seq=ch.change_seq,
                    deleted_at=None,
                    snapshot=place_dto,
                )
            ],
            now=now,
            status_code=201,
            ctx=ctx,
        )

    if command_type == SyncCommandType.WISHLIST_UPSERT:
        is_create = base_version is None or base_version == 0
        if is_create:
            existing_wl = await domain_uow.places.get_wishlist_item_by_id(
                wishlist_item_id=entity_id
            )
            if existing_wl is not None:
                raise _wishlist_version_conflict(
                    existing_wl, detail="Wishlist item already exists with this identifier."
                )

            place_id = UUID(str(canonical_payload["place_id"]))
            place_snapshot = canonical_payload.get("place_snapshot")
            affected: list[AffectedEntityAck] = []
            resolved_place = await domain_uow.places.get_place_by_id(place_id=place_id)

            if isinstance(place_snapshot, Mapping):
                if resolved_place is not None:
                    raise AppError(
                        code=ErrorCode.VERSION_CONFLICT,
                        detail=(
                            "Place already exists with this place_id; omit place_snapshot to "
                            "reference the existing saved place."
                        ),
                        extensions={
                            "conflict_entity_type": "place",
                            "conflict_entity_id": str(resolved_place.id),
                            "server_version": resolved_place.version,
                            "server_snapshot": resolved_place.to_sync_dto(),
                        },
                    )
                snap_display = str(place_snapshot["display_name"])
                snap_native = (
                    str(place_snapshot["native_name"])
                    if place_snapshot.get("native_name") is not None
                    else None
                )
                snap_city = str(place_snapshot["city"])
                snap_country = str(place_snapshot["country_code"])
                snap_city_key = normalize_city_key(snap_city, country_code=snap_country)
                raw_assign_pre = cast(
                    dict[str, LegAssignmentStatus], canonical_payload["leg_assignments"]
                )
                await _validate_wishlist_leg_assignments(
                    domain_uow,
                    trip=trip,
                    place_city=snap_city,
                    place_country_code=snap_country,
                    leg_assignments=raw_assign_pre,
                )
                snap_lat = (
                    float(place_snapshot["latitude"])
                    if place_snapshot.get("latitude") is not None
                    else None
                )
                snap_lon = (
                    float(place_snapshot["longitude"])
                    if place_snapshot.get("longitude") is not None
                    else None
                )
                snap_source = cast(PlaceSourceType, str(place_snapshot["source_type"]))
                snap_ref = (
                    str(place_snapshot["source_ref"])
                    if place_snapshot.get("source_ref") is not None
                    else None
                )
                await _check_and_gate_duplicates(
                    domain_uow,
                    display_name=snap_display,
                    native_name=snap_native,
                    city=snap_city,
                    country_code=snap_country,
                    city_key=snap_city_key,
                    latitude=snap_lat,
                    longitude=snap_lon,
                    source_type=snap_source,
                    source_ref=snap_ref,
                    confirm_duplicate_override=bool(
                        canonical_payload["confirm_duplicate_override"]
                    ),
                    field="body.payload.place_snapshot",
                )
                snap_tz = await _resolve_effective_timezone(
                    domain_uow,
                    trip=trip,
                    city=snap_city,
                    country_code=snap_country,
                    explicit_tz=(
                        str(place_snapshot["iana_timezone"])
                        if place_snapshot.get("iana_timezone") is not None
                        else None
                    ),
                )
                obs_dt = (
                    datetime.fromisoformat(str(place_snapshot["observed_at_utc"])).astimezone(UTC)
                    if place_snapshot.get("observed_at_utc") is not None
                    else now
                )
                exp_dt = (
                    datetime.fromisoformat(str(place_snapshot["expires_at_utc"])).astimezone(UTC)
                    if place_snapshot.get("expires_at_utc") is not None
                    else None
                )
                new_place = StoredPlace(
                    id=place_id,
                    owner_account_id=trip.owner_account_id,
                    display_name=snap_display,
                    native_name=snap_native,
                    normalized_name=fold_vietnamese_text(snap_display),
                    city=snap_city,
                    city_key=snap_city_key,
                    country_code=str(place_snapshot["country_code"]),
                    iana_timezone=snap_tz,
                    address=str(place_snapshot["address"]),
                    category=str(place_snapshot["category"]),
                    latitude=snap_lat,
                    longitude=snap_lon,
                    source_type=snap_source,
                    source_ref=snap_ref,
                    attribution_text=str(place_snapshot["attribution_text"]),
                    is_verified=snap_source != "MANUAL_USER",
                    opening_hours=(
                        dict(place_snapshot["opening_hours"])
                        if place_snapshot.get("opening_hours") is not None
                        else None
                    ),
                    observed_at_utc=obs_dt,
                    expires_at_utc=exp_dt,
                    notes=str(place_snapshot["notes"]),
                    version=1,
                    deleted_at=None,
                    created_at=now,
                    updated_at=now,
                )
                try:
                    resolved_place = await domain_uow.places.create_place(new_place)
                except DuplicatePlaceIdentifierError as exc:
                    raise AppError(
                        code=ErrorCode.VERSION_CONFLICT,
                        detail="Target place identifier is unavailable.",
                    ) from exc

                place_dto = resolved_place.to_sync_dto()
                place_ch = await domain_uow.sync.append_sync_change(
                    scope_id=trip.scope_id,
                    entity_type="place",
                    entity_id=resolved_place.id,
                    change_type=SyncChangeType.UPSERT.value,
                    entity_version=resolved_place.version,
                    origin_operation_id=operation_id,
                    payload_json=place_dto,
                    occurred_at=now,
                )
                affected.append(
                    AffectedEntityAck(
                        entity_type="place",
                        entity_id=resolved_place.id,
                        scope_id=trip.scope_id,
                        committed_version=resolved_place.version,
                        change_seq=place_ch.change_seq,
                        deleted_at=None,
                        snapshot=place_dto,
                    )
                )
            elif resolved_place is None or resolved_place.deleted_at is not None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested place was not found.",
                )

            existing_active_pair = await domain_uow.places.get_active_wishlist_item_for_trip_place(
                trip_id=trip.id,
                place_id=resolved_place.id,
            )
            if existing_active_pair is not None:
                raise _wishlist_version_conflict(
                    existing_active_pair,
                    detail="This place is already on the trip wishlist.",
                )

            raw_assign = cast(dict[str, LegAssignmentStatus], canonical_payload["leg_assignments"])
            await _validate_wishlist_leg_assignments(
                domain_uow,
                trip=trip,
                place_city=resolved_place.city,
                place_country_code=resolved_place.country_code,
                leg_assignments=raw_assign,
            )
            new_item = StoredTripWishlistItem(
                id=entity_id,
                trip_id=trip.id,
                scope_id=trip.scope_id,
                owner_account_id=trip.owner_account_id,
                place_id=resolved_place.id,
                city_key=normalize_city_key(
                    resolved_place.city, country_code=resolved_place.country_code
                ),
                priority=cast(WishlistPriority, str(canonical_payload["priority"])),
                leg_assignments=tuple(sorted(raw_assign.items())),
                opening_hours_override=(
                    dict(canonical_payload["opening_hours_override"])
                    if canonical_payload.get("opening_hours_override") is not None
                    else None
                ),
                notes=str(canonical_payload["notes"]),
                version=1,
                deleted_at=None,
                created_at=now,
                updated_at=now,
            )
            try:
                saved_item = await domain_uow.places.create_wishlist_item(new_item)
            except DuplicateWishlistIdentifierError as exc:
                raise AppError(
                    code=ErrorCode.VERSION_CONFLICT,
                    detail="Target wishlist item identifier is unavailable.",
                ) from exc

            wl_dto = saved_item.to_sync_dto()
            wl_ch = await domain_uow.sync.append_sync_change(
                scope_id=trip.scope_id,
                entity_type="wishlist_item",
                entity_id=saved_item.id,
                change_type=SyncChangeType.UPSERT.value,
                entity_version=saved_item.version,
                origin_operation_id=operation_id,
                payload_json=wl_dto,
                occurred_at=now,
            )
            affected.append(
                AffectedEntityAck(
                    entity_type="wishlist_item",
                    entity_id=saved_item.id,
                    scope_id=trip.scope_id,
                    committed_version=saved_item.version,
                    change_seq=wl_ch.change_seq,
                    deleted_at=None,
                    snapshot=wl_dto,
                )
            )
            await domain_uow.record_audit(
                principal=auth_principal,
                action="wishlist.upsert",
                target_type="wishlist_item",
                target_id=str(saved_item.id),
                before_version=None,
                after_version=saved_item.version,
                request_id=request_id,
                correlation_id=correlation_id,
                operation_id=operation_id,
                metadata={
                    "device_id": device_id,
                    "trip_id": str(trip.id),
                    "place_id": str(resolved_place.id),
                    "priority": saved_item.priority,
                },
            )
            return _build_b4_idempotent_output(
                operation_id=operation_id,
                primary_entity_type="wishlist_item",
                primary_entity_id=saved_item.id,
                trip=trip,
                primary_version=saved_item.version,
                primary_deleted_at=None,
                affected=affected,
                now=now,
                status_code=201,
                ctx=ctx,
            )

        # Update existing wishlist item (`base_version >= 1`).
        existing = await domain_uow.places.get_wishlist_item_by_id(wishlist_item_id=entity_id)
        if existing is None or existing.trip_id != trip.id:
            raise AppError(
                code=ErrorCode.NOT_FOUND,
                detail="The requested wishlist item was not found.",
            )
        if existing.deleted_at is not None or existing.version != base_version:
            raise _wishlist_version_conflict(
                existing, detail="Wishlist item version conflict; refresh and retry."
            )
        if (
            "trip_id" in canonical_payload
            and UUID(str(canonical_payload["trip_id"])) != existing.trip_id
        ):
            raise _val_err(
                "body.payload.trip_id",
                "value_error",
                "Cannot reassign wishlist item to a different trip.",
            )
        if (
            "place_id" in canonical_payload
            and UUID(str(canonical_payload["place_id"])) != existing.place_id
        ):
            raise _val_err(
                "body.payload.place_id",
                "value_error",
                "Cannot change place_id on an existing wishlist item.",
            )

        next_priority = (
            cast(WishlistPriority, str(canonical_payload["priority"]))
            if "priority" in canonical_payload
            else existing.priority
        )
        if "leg_assignments" in canonical_payload:
            linked_place = await domain_uow.places.get_place_by_id(place_id=existing.place_id)
            if linked_place is None or linked_place.deleted_at is not None:
                raise AppError(
                    code=ErrorCode.NOT_FOUND,
                    detail="The requested place was not found.",
                )
            proposed_assign = cast(
                dict[str, LegAssignmentStatus], canonical_payload["leg_assignments"]
            )
            await _validate_wishlist_leg_assignments(
                domain_uow,
                trip=trip,
                place_city=linked_place.city,
                place_country_code=linked_place.country_code,
                leg_assignments=proposed_assign,
            )
            next_assignments = tuple(sorted(proposed_assign.items()))
        else:
            next_assignments = existing.leg_assignments
        next_hours = (
            (
                dict(canonical_payload["opening_hours_override"])
                if canonical_payload["opening_hours_override"] is not None
                else None
            )
            if "opening_hours_override" in canonical_payload
            else existing.opening_hours_override
        )
        next_notes = (
            str(canonical_payload["notes"]) if "notes" in canonical_payload else existing.notes
        )
        updated_item = await domain_uow.places.update_wishlist_item(
            replace(
                existing,
                priority=next_priority,
                leg_assignments=next_assignments,
                opening_hours_override=next_hours,
                notes=next_notes,
                version=existing.version + 1,
                updated_at=now,
            )
        )
        wl_dto = updated_item.to_sync_dto()
        wl_ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="wishlist_item",
            entity_id=updated_item.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=updated_item.version,
            origin_operation_id=operation_id,
            payload_json=wl_dto,
            occurred_at=now,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="wishlist.upsert",
            target_type="wishlist_item",
            target_id=str(updated_item.id),
            before_version=existing.version,
            after_version=updated_item.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={"device_id": device_id, "trip_id": str(trip.id)},
        )
        return _build_b4_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="wishlist_item",
            primary_entity_id=updated_item.id,
            trip=trip,
            primary_version=updated_item.version,
            primary_deleted_at=None,
            affected=[
                AffectedEntityAck(
                    entity_type="wishlist_item",
                    entity_id=updated_item.id,
                    scope_id=trip.scope_id,
                    committed_version=updated_item.version,
                    change_seq=wl_ch.change_seq,
                    deleted_at=None,
                    snapshot=wl_dto,
                )
            ],
            now=now,
            status_code=200,
            ctx=ctx,
        )

    if command_type == SyncCommandType.WISHLIST_OVERRIDE_HOURS:
        existing = await domain_uow.places.get_wishlist_item_by_id(wishlist_item_id=entity_id)
        if existing is None or existing.trip_id != trip.id:
            raise AppError(
                code=ErrorCode.NOT_FOUND,
                detail="The requested wishlist item was not found.",
            )
        if existing.deleted_at is not None or existing.version != base_version:
            raise _wishlist_version_conflict(
                existing, detail="Wishlist item version conflict; refresh and retry."
            )
        next_hours = (
            dict(canonical_payload["opening_hours_override"])
            if canonical_payload["opening_hours_override"] is not None
            else None
        )
        updated_item = await domain_uow.places.update_wishlist_item(
            replace(
                existing,
                opening_hours_override=next_hours,
                version=existing.version + 1,
                updated_at=now,
            )
        )
        wl_dto = updated_item.to_sync_dto()
        wl_ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="wishlist_item",
            entity_id=updated_item.id,
            change_type=SyncChangeType.UPSERT.value,
            entity_version=updated_item.version,
            origin_operation_id=operation_id,
            payload_json=wl_dto,
            occurred_at=now,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="wishlist.override_hours",
            target_type="wishlist_item",
            target_id=str(updated_item.id),
            before_version=existing.version,
            after_version=updated_item.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={
                "device_id": device_id,
                "trip_id": str(trip.id),
                "cleared": next_hours is None,
            },
        )
        return _build_b4_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="wishlist_item",
            primary_entity_id=updated_item.id,
            trip=trip,
            primary_version=updated_item.version,
            primary_deleted_at=None,
            affected=[
                AffectedEntityAck(
                    entity_type="wishlist_item",
                    entity_id=updated_item.id,
                    scope_id=trip.scope_id,
                    committed_version=updated_item.version,
                    change_seq=wl_ch.change_seq,
                    deleted_at=None,
                    snapshot=wl_dto,
                )
            ],
            now=now,
            status_code=200,
            ctx=ctx,
        )

    if command_type == SyncCommandType.WISHLIST_REMOVE:
        existing = await domain_uow.places.get_wishlist_item_by_id(wishlist_item_id=entity_id)
        if existing is None or existing.trip_id != trip.id:
            raise AppError(
                code=ErrorCode.NOT_FOUND,
                detail="The requested wishlist item was not found.",
            )
        if existing.deleted_at is not None or existing.version != base_version:
            raise _wishlist_version_conflict(
                existing, detail="Wishlist item version conflict; refresh and retry."
            )
        deleted_item = await domain_uow.places.update_wishlist_item(
            replace(
                existing,
                version=existing.version + 1,
                deleted_at=now,
                updated_at=now,
            )
        )
        tomb_dto = deleted_item.to_tombstone_dto()
        wl_ch = await domain_uow.sync.append_sync_change(
            scope_id=trip.scope_id,
            entity_type="wishlist_item",
            entity_id=deleted_item.id,
            change_type=SyncChangeType.TOMBSTONE.value,
            entity_version=deleted_item.version,
            origin_operation_id=operation_id,
            payload_json=tomb_dto,
            occurred_at=now,
        )
        await domain_uow.record_audit(
            principal=auth_principal,
            action="wishlist.remove",
            target_type="wishlist_item",
            target_id=str(deleted_item.id),
            before_version=existing.version,
            after_version=deleted_item.version,
            request_id=request_id,
            correlation_id=correlation_id,
            operation_id=operation_id,
            metadata={"device_id": device_id, "trip_id": str(trip.id)},
        )
        return _build_b4_idempotent_output(
            operation_id=operation_id,
            primary_entity_type="wishlist_item",
            primary_entity_id=deleted_item.id,
            trip=trip,
            primary_version=deleted_item.version,
            primary_deleted_at=deleted_item.deleted_at,
            affected=[
                AffectedEntityAck(
                    entity_type="wishlist_item",
                    entity_id=deleted_item.id,
                    scope_id=trip.scope_id,
                    committed_version=deleted_item.version,
                    change_seq=wl_ch.change_seq,
                    deleted_at=deleted_item.deleted_at,
                    snapshot=tomb_dto,
                )
            ],
            now=now,
            status_code=200,
            ctx=ctx,
        )

    raise _val_err("body.command_type", "literal_error", "Unsupported Places/Wishlist command.")
