from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from travel_partner.core.ports import IdempotencyFingerprint

_MANDATORY_ESCAPES: dict[str, str] = {
    '"': '\\"',
    "\\": "\\\\",
    "\b": "\\b",
    "\f": "\\f",
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
}


class CanonicalJsonError(ValueError):
    """Raised when an input cannot be parsed or serialized under strict RFC 8785 rules."""


def _reject_duplicate_object_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise CanonicalJsonError(f"Duplicate JSON object key is not permitted: {key!r}.")
        result[key] = value
    return result


def _reject_non_finite_constant(token: str) -> Any:
    raise CanonicalJsonError(f"Non-finite JSON constant is not permitted: {token!r}.")


def parse_strict_json_object(raw: str | bytes) -> dict[str, Any]:
    """Parse a JSON object while rejecting duplicate member names and NaN/Infinity constants."""
    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CanonicalJsonError("JSON input must be valid UTF-8.") from exc
    else:
        text = raw

    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_object_keys,
            parse_constant=_reject_non_finite_constant,
        )
    except CanonicalJsonError:
        raise
    except (json.JSONDecodeError, ValueError) as exc:
        raise CanonicalJsonError("Input must be a valid JSON document.") from exc

    if not isinstance(parsed, dict):
        raise CanonicalJsonError("Top-level JSON value must be an object.")
    return parsed


def _encode_jcs_string(value: str) -> str:
    out: list[str] = ['"']
    for ch in value:
        code_point = ord(ch)
        if 0xD800 <= code_point <= 0xDFFF:
            raise CanonicalJsonError("Lone UTF-16 surrogate code points are not permitted.")
        escaped = _MANDATORY_ESCAPES.get(ch)
        if escaped is not None:
            out.append(escaped)
        elif code_point < 0x20:
            out.append(f"\\u{code_point:04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _utf16_sort_key(key: str) -> bytes:
    # RFC 8785 Section 3.2.3 sorts object property names by UTF-16 code units.
    try:
        return key.encode("utf-16-be")
    except UnicodeEncodeError as exc:
        raise CanonicalJsonError("Object key contains invalid surrogate code points.") from exc


def canonicalize_jcs(value: Any) -> str:
    """Serialize a normalized JSON value using RFC 8785 (JCS) without floating-point values."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        raise CanonicalJsonError(
            "Floating-point values are not permitted in canonical command envelopes; "
            "use canonical decimal strings or exact integers."
        )
    if isinstance(value, str):
        return _encode_jcs_string(value)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(canonicalize_jcs(item) for item in value) + "]"
    if isinstance(value, Mapping):
        keys: list[str] = []
        for key in value:
            if not isinstance(key, str):
                raise CanonicalJsonError("Canonical JSON object keys must be strings.")
            keys.append(key)
        keys.sort(key=_utf16_sort_key)
        members = [f"{_encode_jcs_string(key)}:{canonicalize_jcs(value[key])}" for key in keys]
        return "{" + ",".join(members) + "}"
    raise CanonicalJsonError(
        f"Unsupported value type in canonical JSON envelope: {type(value).__name__}."
    )


def compute_sha256_hex(canonical_json: str) -> str:
    """Compute lowercase SHA-256 hex digest of UTF-8 canonical JSON bytes."""
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


def compute_command_fingerprint(
    *,
    command_type: str,
    schema_version: str,
    payload: Mapping[str, Any],
    rule_set_version: str | None = None,
) -> IdempotencyFingerprint:
    """Compute canonical payload and semantic-envelope SHA-256 digests per RFC 8785."""
    if not command_type or command_type != command_type.strip():
        raise CanonicalJsonError("command_type must be a non-empty canonical string.")
    if not schema_version or schema_version != schema_version.strip():
        raise CanonicalJsonError("schema_version must be a non-empty canonical string.")
    if rule_set_version is not None and (
        not rule_set_version or rule_set_version != rule_set_version.strip()
    ):
        raise CanonicalJsonError("rule_set_version must be None or a non-empty canonical string.")

    payload_canonical = canonicalize_jcs(payload)
    payload_hash = compute_sha256_hex(payload_canonical)
    envelope = {
        "command_type": command_type,
        "schema_version": schema_version,
        "rule_set_version": rule_set_version,
        "payload": payload,
    }
    fingerprint_hash = compute_sha256_hex(canonicalize_jcs(envelope))
    return IdempotencyFingerprint(
        command_type=command_type,
        schema_version=schema_version,
        rule_set_version=rule_set_version,
        payload_hash=payload_hash,
        fingerprint_hash=fingerprint_hash,
    )
