from __future__ import annotations

from datetime import UTC, datetime

from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.modules.accounts.domain.validators import (
    CURRENCY_REGISTRY_VERSION,
    SUPPORTED_CURRENCIES_V1,
    validate_iana_timezone,
)
from travel_partner.modules.trips.domain.entities import TripStatus

DEFAULT_EXPECTED_TRAVELERS = 1
MIN_EXPECTED_TRAVELERS = 1
MAX_EXPECTED_TRAVELERS = 20
MAX_TRIP_TITLE_LENGTH = 160
MAX_DESTINATION_SUMMARY_LENGTH = 160
MAX_TRIP_NOTES_LENGTH = 2000

# R1.0 Solo trips initialize in EXPLORING and allow direct field updates strictly while EXPLORING.
MUTABLE_TRIP_STATUSES_R1: frozenset[TripStatus] = frozenset({TripStatus.EXPLORING})


def _validation_error(field: str, code: str, message: str) -> AppError:
    return AppError(
        code=ErrorCode.VALIDATION_ERROR,
        detail="Request validation failed.",
        validation_issues=({"field": field, "code": code, "message": message},),
    )


def _has_disallowed_control_chars(value: str, *, allow_multiline: bool = False) -> bool:
    allowed = {0x09, 0x0A, 0x0D} if allow_multiline else set()
    return any((ord(ch) < 0x20 and ord(ch) not in allowed) or ord(ch) == 0x7F for ch in value)


def validate_trip_title(value: str, *, field: str = "body.payload.title") -> str:
    """Validate and trim a non-blank Unicode trip title (1..160 chars)."""
    trimmed = value.strip()
    if not trimmed:
        raise _validation_error(field, "string_too_short", "Trip title must not be blank.")
    if len(trimmed) > MAX_TRIP_TITLE_LENGTH:
        raise _validation_error(
            field,
            "string_too_long",
            "Trip title exceeds the maximum allowed length.",
        )
    if _has_disallowed_control_chars(trimmed):
        raise _validation_error(
            field,
            "value_error",
            "Trip title must not contain control characters.",
        )
    return trimmed


def validate_destination_summary(
    value: str,
    *,
    field: str = "body.payload.destination_summary",
) -> str:
    """Validate and trim a non-blank Unicode destination summary (1..160 chars)."""
    trimmed = value.strip()
    if not trimmed:
        raise _validation_error(
            field,
            "string_too_short",
            "Destination summary must not be blank.",
        )
    if len(trimmed) > MAX_DESTINATION_SUMMARY_LENGTH:
        raise _validation_error(
            field,
            "string_too_long",
            "Destination summary exceeds the maximum allowed length.",
        )
    if _has_disallowed_control_chars(trimmed):
        raise _validation_error(
            field,
            "value_error",
            "Destination summary must not contain control characters.",
        )
    return trimmed


def validate_trip_notes(value: str, *, field: str = "body.payload.notes") -> str:
    """Validate Unicode trip notes (0..2000 chars, allowing standard whitespace/newlines)."""
    if len(value) > MAX_TRIP_NOTES_LENGTH:
        raise _validation_error(
            field,
            "string_too_long",
            "Trip notes exceed the maximum allowed length.",
        )
    if _has_disallowed_control_chars(value, allow_multiline=True):
        raise _validation_error(
            field,
            "value_error",
            "Trip notes must not contain control characters.",
        )
    return value


def validate_base_currency(value: str, *, field: str = "body.payload.base_currency") -> str:
    """Validate uppercase ISO-4217 currency code against ADR-005 iso4217-subset/v1."""
    if value not in SUPPORTED_CURRENCIES_V1:
        raise _validation_error(
            field,
            "enum",
            "Value is not a supported ISO-4217 currency code.",
        )
    return value


def validate_expected_travelers(
    value: int,
    *,
    field: str = "body.payload.expected_travelers",
) -> int:
    """Validate Solo budget traveler assumption (1..20 strict integer)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise _validation_error(field, "int_type", "Expected travelers must be an integer.")
    if not (MIN_EXPECTED_TRAVELERS <= value <= MAX_EXPECTED_TRAVELERS):
        raise _validation_error(
            field,
            "value_error",
            "Expected travelers must be between 1 and 20.",
        )
    return value


def validate_optional_trip_timezone(value: str | None, *, field: str) -> str | None:
    """Validate an optional canonical IANA timezone identifier."""
    if value is None:
        return None
    return validate_iana_timezone(value, field=field)


def validate_trip_time_boundaries(
    start_at_utc: datetime | None,
    end_at_utc: datetime | None,
) -> tuple[datetime | None, datetime | None]:
    """Validate timezone-aware UTC boundary instants and enforce end_at_utc >= start_at_utc."""
    normalized_start: datetime | None = None
    normalized_end: datetime | None = None
    if start_at_utc is not None:
        if start_at_utc.tzinfo is None:
            raise _validation_error(
                "body.payload.start_at_utc",
                "datetime_parsing",
                "Timestamp must include a timezone offset.",
            )
        normalized_start = start_at_utc.astimezone(UTC)
    if end_at_utc is not None:
        if end_at_utc.tzinfo is None:
            raise _validation_error(
                "body.payload.end_at_utc",
                "datetime_parsing",
                "Timestamp must include a timezone offset.",
            )
        normalized_end = end_at_utc.astimezone(UTC)
    if (
        normalized_start is not None
        and normalized_end is not None
        and normalized_end < normalized_start
    ):
        raise _validation_error(
            "body.payload.end_at_utc",
            "value_error",
            "Trip end timestamp must be on or after start timestamp.",
        )
    return normalized_start, normalized_end


__all__ = [
    "CURRENCY_REGISTRY_VERSION",
    "DEFAULT_EXPECTED_TRAVELERS",
    "MUTABLE_TRIP_STATUSES_R1",
    "validate_base_currency",
    "validate_destination_summary",
    "validate_expected_travelers",
    "validate_optional_trip_timezone",
    "validate_trip_notes",
    "validate_trip_time_boundaries",
    "validate_trip_title",
]
