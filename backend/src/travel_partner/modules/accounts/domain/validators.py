from __future__ import annotations

import re
from zoneinfo import available_timezones

from travel_partner.core.errors import AppError, ErrorCode

CURRENCY_REGISTRY_VERSION = "iso4217-subset/v1"

# Exact ADR-005 iso4217-subset/v1 currency set (0-, 2-, and 3-decimal scales).
SUPPORTED_CURRENCIES_V1: frozenset[str] = frozenset(
    {
        # 0-decimal currencies
        "VND",
        "JPY",
        "KRW",
        # 2-decimal currencies
        "USD",
        "EUR",
        "SGD",
        "THB",
        "GBP",
        "AUD",
        "CAD",
        "CHF",
        "CNY",
        "HKD",
        "TWD",
        # 3-decimal currencies
        "KWD",
        "BHD",
        "OMR",
        "JOD",
        "TND",
    }
)

SUPPORTED_LOCALES_R1: frozenset[str] = frozenset({"en"})

DEFAULT_DISPLAY_NAME = "Traveler"
DEFAULT_PREFERRED_LOCALE = "en"
DEFAULT_PREFERRED_CURRENCY = "USD"
DEFAULT_HOME_TIMEZONE = "UTC"
DEFAULT_DEVICE_ID = "unknown-device"
DEFAULT_DEVICE_LABEL = "Unknown Device"

_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_VALID_IANA_TIMEZONES: frozenset[str] = frozenset(
    tz
    for tz in (available_timezones() | {"UTC"})
    if tz == "UTC" or ("/" in tz and not tz.startswith("Etc/"))
)


def _validation_error(field: str, code: str, message: str) -> AppError:
    return AppError(
        code=ErrorCode.VALIDATION_ERROR,
        detail="Request validation failed.",
        validation_issues=({"field": field, "code": code, "message": message},),
    )


def _contains_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def validate_display_name(value: str, *, field: str = "body.display_name") -> str:
    """Validate and trim a Unicode display name (1..120 chars, no control chars)."""
    trimmed = value.strip()
    if not trimmed:
        raise _validation_error(field, "string_too_short", "Display name must not be blank.")
    if len(trimmed) > 120:
        raise _validation_error(
            field,
            "string_too_long",
            "Display name exceeds the maximum allowed length.",
        )
    if _contains_control_chars(trimmed):
        raise _validation_error(
            field,
            "value_error",
            "Display name must not contain control characters.",
        )
    return trimmed


def validate_preferred_locale(value: str, *, field: str = "body.preferred_locale") -> str:
    """Validate R1 supported UI locale."""
    if value not in SUPPORTED_LOCALES_R1:
        raise _validation_error(field, "enum", "Value is not a supported locale.")
    return value


def validate_preferred_currency(value: str, *, field: str = "body.preferred_currency") -> str:
    """Validate uppercase ISO-4217 currency against ADR-005 iso4217-subset/v1."""
    if value not in SUPPORTED_CURRENCIES_V1:
        raise _validation_error(
            field,
            "enum",
            "Value is not a supported ISO-4217 currency code.",
        )
    return value


def validate_iana_timezone(value: str, *, field: str = "body.home_timezone") -> str:
    """Validate a strict canonical IANA timezone key (rejecting fixed offsets and abbreviations)."""
    if (
        not value
        or value != value.strip()
        or len(value) > 64
        or _contains_control_chars(value)
        or value not in _VALID_IANA_TIMEZONES
    ):
        raise _validation_error(
            field,
            "value_error",
            "Value must be a canonical IANA timezone identifier.",
        )
    return value


def validate_device_id(value: str, *, field: str = "body.device_id") -> str:
    """Validate non-security client device installation identifier metadata."""
    if not _DEVICE_ID_RE.fullmatch(value):
        raise _validation_error(
            field,
            "string_pattern_mismatch",
            "Value does not match the required device identifier format.",
        )
    return value


def validate_device_label(value: str, *, field: str = "body.device_label") -> str:
    """Validate and trim a non-security Unicode device display label (1..120 chars)."""
    trimmed = value.strip()
    if not trimmed:
        raise _validation_error(field, "string_too_short", "Device label must not be blank.")
    if len(trimmed) > 120:
        raise _validation_error(
            field,
            "string_too_long",
            "Device label exceeds the maximum allowed length.",
        )
    if _contains_control_chars(trimmed):
        raise _validation_error(
            field,
            "value_error",
            "Device label must not contain control characters.",
        )
    return trimmed
