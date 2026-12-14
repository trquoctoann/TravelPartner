"""Stateless HMAC-SHA256 server-signed preview tokens for two-phase structural/date apply.

Pure core helper (stdlib + core.canonical_json only) binding online preview tokens to:
- preview kind (`candidate_route` | `trip_plan` | `materialize_dates`)
- owning internal account ID and trip/entity UUIDs (blocks cross-account/entity replay)
- authoritative base revision, domain rule-set version, JCS preview_input_hash, and expiry UTC.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from travel_partner.core.canonical_json import (
    CanonicalJsonError,
    canonicalize_jcs,
    parse_strict_json_object,
)

PreviewTokenKind = Literal[
    "candidate_route",
    "trip_plan",
    "materialize_dates",
    "ripple_shift",
    "disruption_recovery",
    "transport_switch",
    "trip_cancel",
    "trip_boundaries",
]

_ENVELOPE_VERSION = "tpv1"
_VALID_KINDS: frozenset[str] = frozenset(
    {
        "candidate_route",
        "trip_plan",
        "materialize_dates",
        "ripple_shift",
        "disruption_recovery",
        "transport_switch",
        "trip_cancel",
        "trip_boundaries",
    }
)
DEFAULT_PREVIEW_TTL_SECONDS = 900


@dataclass(frozen=True, slots=True)
class PreviewTokenClaims:
    """Verified claims extracted from a server-signed structural or date preview token."""

    kind: PreviewTokenKind
    account_id: str
    trip_id: str
    entity_id: str
    base_revision: int
    rule_set_version: str
    preview_input_hash: str
    expires_at_utc: datetime
    domain_token: str | None = None


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


_B64_DECODE_ERRORS: tuple[type[Exception], ...] = (ValueError, TypeError)


def _b64url_decode(segment: str) -> bytes | None:
    if not segment or not segment.isascii():
        return None
    pad = "=" * ((4 - (len(segment) % 4)) % 4)
    try:
        return base64.urlsafe_b64decode(segment + pad)
    except _B64_DECODE_ERRORS:
        return None


class PreviewTokenSigner:
    """Stateless HMAC-SHA256 signer/verifier for online two-phase preview tokens."""

    def __init__(self, secret_key: bytes) -> None:
        if len(secret_key) < 16:
            raise ValueError("Preview token signing key must be at least 16 bytes.")
        self._secret_key = bytes(secret_key)

    @classmethod
    def generate(cls) -> PreviewTokenSigner:
        """Create a process-ephemeral cryptographically random signer."""
        return cls(secrets.token_bytes(32))

    def sign(self, claims: PreviewTokenClaims) -> str:
        exp_ts = int(claims.expires_at_utc.astimezone(UTC).timestamp())
        payload_obj: dict[str, object] = {
            "k": claims.kind,
            "aid": claims.account_id,
            "tid": claims.trip_id,
            "eid": claims.entity_id,
            "rev": claims.base_revision,
            "rsv": claims.rule_set_version,
            "h": claims.preview_input_hash,
            "exp": exp_ts,
            "dt": claims.domain_token,
        }
        payload_bytes = canonicalize_jcs(payload_obj).encode("utf-8")
        encoded_payload = _b64url_encode(payload_bytes)
        signing_input = f"{_ENVELOPE_VERSION}.{encoded_payload}".encode("ascii")
        mac = hmac.new(self._secret_key, signing_input, hashlib.sha256).digest()
        return f"{_ENVELOPE_VERSION}.{encoded_payload}.{_b64url_encode(mac)}"

    def verify(self, token: str) -> PreviewTokenClaims | None:
        """Verify HMAC signature and decode strict claims; return None on any mismatch."""
        if not token or not token.isascii():
            return None
        parts = token.split(".")
        if len(parts) != 3 or parts[0] != _ENVELOPE_VERSION:
            return None
        encoded_payload, encoded_mac = parts[1], parts[2]
        provided_mac = _b64url_decode(encoded_mac)
        if provided_mac is None or len(provided_mac) != 32:
            return None
        try:
            signing_input = f"{_ENVELOPE_VERSION}.{encoded_payload}".encode("ascii")
        except UnicodeEncodeError:
            return None
        expected_mac = hmac.new(self._secret_key, signing_input, hashlib.sha256).digest()
        if not hmac.compare_digest(provided_mac, expected_mac):
            return None

        payload_bytes = _b64url_decode(encoded_payload)
        if payload_bytes is None:
            return None
        try:
            raw = parse_strict_json_object(payload_bytes)
        except CanonicalJsonError:
            return None

        kind_raw = raw.get("k")
        aid = raw.get("aid")
        tid = raw.get("tid")
        eid = raw.get("eid")
        rev = raw.get("rev")
        rsv = raw.get("rsv")
        h = raw.get("h")
        exp = raw.get("exp")
        dt = raw.get("dt")
        if (
            not isinstance(kind_raw, str)
            or kind_raw not in _VALID_KINDS
            or not isinstance(aid, str)
            or not aid
            or not isinstance(tid, str)
            or not tid
            or not isinstance(eid, str)
            or not eid
            or isinstance(rev, bool)
            or not isinstance(rev, int)
            or rev < 1
            or not isinstance(rsv, str)
            or not rsv
            or not isinstance(h, str)
            or len(h) != 64
            or isinstance(exp, bool)
            or not isinstance(exp, int)
            or exp < 0
            or (dt is not None and not isinstance(dt, str))
        ):
            return None

        kind_map: dict[str, PreviewTokenKind] = {
            "candidate_route": "candidate_route",
            "trip_plan": "trip_plan",
            "materialize_dates": "materialize_dates",
            "ripple_shift": "ripple_shift",
            "disruption_recovery": "disruption_recovery",
            "transport_switch": "transport_switch",
            "trip_cancel": "trip_cancel",
            "trip_boundaries": "trip_boundaries",
        }
        kind = kind_map[kind_raw]
        return PreviewTokenClaims(
            kind=kind,
            account_id=aid,
            trip_id=tid,
            entity_id=eid,
            base_revision=rev,
            rule_set_version=rsv,
            preview_input_hash=h,
            expires_at_utc=datetime.fromtimestamp(exp, tz=UTC),
            domain_token=dt,
        )
