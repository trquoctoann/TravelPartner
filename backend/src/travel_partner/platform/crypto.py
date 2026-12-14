"""AES-256-GCM encryption & fail-closed redaction for booking confirmation references."""

from __future__ import annotations

import base64
import binascii
import os
from uuid import UUID

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from travel_partner.core.ports import ProtectedConfirmationRef, redact_confirmation_ref

_ENC_PREFIX = "enc:v1:"
_REDACTED_PREFIX = "redacted:"
_NONCE_BYTES = 12


def parse_booking_ref_key_bytes(raw_key: str) -> bytes:
    """Parse a 32-byte AES-256 key encoded as 64-char hex or base64/base64url."""
    cleaned = raw_key.strip()
    if not cleaned:
        raise ValueError("TP_BOOKING_REF_ENCRYPTION_KEY must not be empty.")
    if len(cleaned) == 64:
        try:
            key = bytes.fromhex(cleaned)
            if len(key) == 32:
                return key
        except ValueError:
            pass
    padded = cleaned + ("=" * ((4 - len(cleaned) % 4) % 4))
    for decoder in (base64.urlsafe_b64decode, base64.b64decode):
        try:
            key = decoder(padded.encode("ascii"))
        except ValueError, binascii.Error, UnicodeEncodeError:
            continue
        if len(key) == 32:
            return key
    raise ValueError(
        "TP_BOOKING_REF_ENCRYPTION_KEY must decode to exactly 32 bytes (hex or base64)."
    )


def _build_aad(*, owner_account_id: UUID, trip_id: UUID, booking_id: UUID) -> bytes:
    return f"booking-ref|v1|{owner_account_id}|{trip_id}|{booking_id}".encode()


class AesGcmBookingRefProtector:
    """Encrypts booking confirmation refs with AES-256-GCM + AAD, or redacts fail-closed."""

    def __init__(self, key_bytes: bytes | None = None) -> None:
        if key_bytes is not None and len(key_bytes) != 32:
            raise ValueError("AES-256-GCM key must be exactly 32 bytes.")
        self._aesgcm = AESGCM(key_bytes) if key_bytes is not None else None

    @classmethod
    def from_encoded_key(cls, raw_key: str | None) -> AesGcmBookingRefProtector:
        if raw_key is None or not raw_key.strip():
            return cls(key_bytes=None)
        return cls(key_bytes=parse_booking_ref_key_bytes(raw_key))

    @property
    def encryption_enabled(self) -> bool:
        return self._aesgcm is not None

    def protect(
        self,
        raw_ref: str,
        *,
        owner_account_id: UUID,
        trip_id: UUID,
        booking_id: UUID,
    ) -> ProtectedConfirmationRef:
        cleaned = raw_ref.strip()
        masked = redact_confirmation_ref(cleaned)
        if self._aesgcm is None:
            return ProtectedConfirmationRef(
                redacted=masked,
                encrypted_or_redacted=f"{_REDACTED_PREFIX}{masked}",
            )
        nonce = os.urandom(_NONCE_BYTES)
        aad = _build_aad(
            owner_account_id=owner_account_id,
            trip_id=trip_id,
            booking_id=booking_id,
        )
        ciphertext = self._aesgcm.encrypt(nonce, cleaned.encode("utf-8"), aad)
        encoded = base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")
        return ProtectedConfirmationRef(
            redacted=masked,
            encrypted_or_redacted=f"{_ENC_PREFIX}{encoded}",
        )

    def decrypt(
        self,
        stored_value: str,
        *,
        owner_account_id: UUID,
        trip_id: UUID,
        booking_id: UUID,
    ) -> str | None:
        """Decrypt an `enc:v1:` token bound to the exact owner/trip/booking AAD."""
        if not stored_value.startswith(_ENC_PREFIX):
            return None
        if self._aesgcm is None:
            raise RuntimeError("Booking reference encryption key is not configured.")
        raw_blob = base64.urlsafe_b64decode(stored_value[len(_ENC_PREFIX) :].encode("ascii"))
        if len(raw_blob) <= _NONCE_BYTES:
            raise ValueError("Invalid encrypted booking reference payload.")
        nonce = raw_blob[:_NONCE_BYTES]
        ciphertext = raw_blob[_NONCE_BYTES:]
        aad = _build_aad(
            owner_account_id=owner_account_id,
            trip_id=trip_id,
            booking_id=booking_id,
        )
        plaintext = self._aesgcm.decrypt(nonce, ciphertext, aad)
        return plaintext.decode("utf-8")
