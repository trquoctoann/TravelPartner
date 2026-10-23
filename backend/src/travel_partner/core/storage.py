from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

_OBJECT_KEY_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_CONTENT_TYPE_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,63}/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]{0,63}"
    r"(?:\s*;[^\r\n]{1,128})?$"
)
_MAX_OBJECT_KEY_LENGTH = 255
_MAX_OBJECT_KEY_SEGMENTS = 8


class StorageProviderKind(StrEnum):
    """Explicit configured object storage adapter identifier stored inside neutral locators."""

    LOCAL = "local"
    SUPABASE = "supabase"
    S3 = "s3"


class DigestVerificationState(StrEnum):
    """Distinguishes server-streamed SHA-256 verification from unverified provider metadata."""

    SERVER_VERIFIED = "server_verified"
    UNVERIFIED_METADATA = "unverified_metadata"


class StorageError(Exception):
    """Base redacted storage error; never carries signed URLs, credentials, or raw paths."""


class StorageNotFoundError(StorageError):
    """Target object or requested object version does not exist."""


class StorageConflictError(StorageError):
    """Create-only collision, tombstone reuse, or delete fingerprint/locator mismatch."""


class StorageIntegrityError(StorageError):
    """Streamed content size or SHA-256 digest does not match expected fingerprint."""


class StorageTooLargeError(StorageError):
    """Upload or download stream exceeds the configured byte cap."""


class StoragePermissionDeniedError(StorageError):
    """Caller or backend lacks permission, or path containment/symlink checks failed."""


class StorageTransientError(StorageError):
    """Temporary network, timeout, throttling, or upstream 5xx provider failure."""


class StorageUnsupportedCapabilityError(StorageError):
    """Requested capability (such as provider versioning or signed URLs) is unsupported."""


def validate_opaque_object_key(object_key: str) -> str:
    """Validate an opaque logical object key free of traversal, symlinks, or URL separators."""
    if not isinstance(object_key, str) or not object_key or object_key != object_key.strip():
        raise ValueError("object_key must be a non-empty canonical string.")
    if len(object_key) > _MAX_OBJECT_KEY_LENGTH:
        raise ValueError(f"object_key exceeds maximum length ({_MAX_OBJECT_KEY_LENGTH}).")
    if "\\" in object_key or object_key.startswith("/") or object_key.endswith("/"):
        raise ValueError("object_key must not contain backslashes or leading/trailing slashes.")
    segments = object_key.split("/")
    if len(segments) > _MAX_OBJECT_KEY_SEGMENTS:
        raise ValueError(f"object_key exceeds maximum segment depth ({_MAX_OBJECT_KEY_SEGMENTS}).")
    for segment in segments:
        if segment in {"", ".", ".."} or not _OBJECT_KEY_SEGMENT_RE.fullmatch(segment):
            raise ValueError("object_key contains an invalid path segment.")
    return object_key


def validate_sha256_hex(digest: str) -> str:
    """Validate a lowercase 64-character hexadecimal SHA-256 digest."""
    if not isinstance(digest, str) or not _SHA256_HEX_RE.fullmatch(digest):
        raise ValueError("expected_sha256 must be a 64-character lowercase hex SHA-256 digest.")
    return digest


def validate_content_type(content_type: str) -> str:
    """Validate a single-line MIME content type string without header injection characters."""
    if not isinstance(content_type, str) or not _CONTENT_TYPE_RE.fullmatch(content_type.strip()):
        raise ValueError("content_type must be a valid MIME type string.")
    return content_type.strip()


def validate_expected_size(expected_size: int, *, max_object_bytes: int) -> int:
    """Validate expected byte size against non-negativity and the adapter hard byte cap."""
    if isinstance(expected_size, bool) or not isinstance(expected_size, int) or expected_size < 0:
        raise ValueError("expected_size must be a non-negative integer.")
    if expected_size > max_object_bytes:
        raise StorageTooLargeError("Object size exceeds the configured maximum byte limit.")
    return expected_size


@dataclass(frozen=True, slots=True)
class StorageCapabilities:
    """Explicit capabilities declared by an ObjectStorage adapter without faking unsupported ops."""

    supports_provider_versioning: bool
    supports_signed_urls: bool
    supports_conditional_create: bool
    supports_conditional_delete: bool


@dataclass(frozen=True, slots=True)
class ObjectLocator:
    """Provider-neutral persistent locator bound to an immutable logical object."""

    provider: StorageProviderKind
    namespace: str
    object_key: str
    provider_version: str | None = None


@dataclass(frozen=True, slots=True)
class StoredObject:
    """Verified outcome returned by ObjectStorage.put after server-side size and SHA-256 checks."""

    locator: ObjectLocator
    byte_size: int
    sha256: str
    content_type: str
    digest_state: DigestVerificationState = DigestVerificationState.SERVER_VERIFIED


@dataclass(frozen=True, slots=True)
class ObjectStat:
    """Metadata returned by ObjectStorage.stat; never claims metadata-only reads verified bytes."""

    locator: ObjectLocator
    byte_size: int
    content_type: str
    sha256: str | None
    digest_state: DigestVerificationState
    supports_provider_versioning: bool


@dataclass(slots=True)
class ObjectDownload:
    """Streaming download handle whose chunks iterator verifies size and SHA-256 at EOF."""

    locator: ObjectLocator
    byte_size: int
    content_type: str
    expected_sha256: str | None
    chunks: AsyncIterator[bytes]


@dataclass(frozen=True, slots=True)
class SignedAccessUrl:
    """Short-lived provider read URL; excluded from repr so logs/tracebacks never leak it."""

    url: str = field(repr=False)
    expires_in_seconds: int
    method: str = "GET"


async def verified_chunk_stream(
    raw_chunks: AsyncIterator[bytes],
    *,
    max_object_bytes: int,
    expected_size: int | None = None,
    expected_sha256: str | None = None,
) -> AsyncIterator[bytes]:
    """Yield chunks while enforcing byte cap and verifying total size and SHA-256 at EOF."""
    normalized_sha = validate_sha256_hex(expected_sha256) if expected_sha256 is not None else None
    hasher = hashlib.sha256()
    total_bytes = 0
    try:
        async for chunk in raw_chunks:
            if not chunk:
                continue
            total_bytes += len(chunk)
            if total_bytes > max_object_bytes:
                raise StorageTooLargeError("Downloaded stream exceeded maximum byte cap.")
            hasher.update(chunk)
            yield chunk
    finally:
        aclose = getattr(raw_chunks, "aclose", None)
        if callable(aclose):
            await aclose()

    if expected_size is not None and total_bytes != expected_size:
        raise StorageIntegrityError("Downloaded byte size did not match expected object size.")
    if normalized_sha is not None and hasher.hexdigest() != normalized_sha:
        raise StorageIntegrityError("Downloaded SHA-256 digest did not match expected checksum.")


async def read_verified_bytes(download: ObjectDownload) -> bytes:
    """Buffer a download stream completely, returning bytes only after EOF verification passes."""
    parts: list[bytes] = []
    async for chunk in download.chunks:
        parts.append(chunk)
    return b"".join(parts)


class ObjectStorage(Protocol):
    """Provider-neutral private object storage port with create-only and verification semantics."""

    @property
    def provider(self) -> StorageProviderKind: ...

    @property
    def capabilities(self) -> StorageCapabilities: ...

    async def put(
        self,
        *,
        object_key: str,
        stream: AsyncIterable[bytes],
        expected_size: int,
        expected_sha256: str,
        content_type: str,
    ) -> StoredObject: ...

    async def download(
        self,
        locator: ObjectLocator,
        *,
        expected_size: int | None = None,
        expected_sha256: str | None = None,
    ) -> ObjectDownload: ...

    async def stat(self, locator: ObjectLocator) -> ObjectStat: ...

    async def delete(
        self,
        locator: ObjectLocator,
        *,
        expected_object_key: str,
        expected_size: int,
        expected_sha256: str,
    ) -> None: ...

    async def create_signed_read_url(
        self,
        locator: ObjectLocator,
        *,
        ttl_seconds: int | None = None,
    ) -> SignedAccessUrl: ...

    async def close(self) -> None: ...


class LogicalKeyStatus(StrEnum):
    ACTIVE = "active"
    DELETED = "deleted"


@dataclass(frozen=True, slots=True)
class LogicalObjectRecord:
    """Application reservation/tombstone preventing reuse of deleted logical object keys."""

    object_key: str
    status: LogicalKeyStatus
    locator: ObjectLocator | None = None
    byte_size: int | None = None
    sha256: str | None = None


class LogicalKeyRegistry(Protocol):
    """Port tracking global logical key uniqueness and permanent deletion tombstones."""

    async def get(self, object_key: str) -> LogicalObjectRecord | None: ...

    async def assert_writable(
        self,
        *,
        object_key: str,
        expected_size: int,
        expected_sha256: str,
    ) -> LogicalObjectRecord | None: ...

    async def record_active(self, stored: StoredObject) -> None: ...

    async def mark_deleted(self, object_key: str) -> None: ...


class InMemoryLogicalKeyRegistry:
    """Concurrency-safe in-memory logical key reservation/tombstone store for foundation tests."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._records: dict[str, LogicalObjectRecord] = {}

    async def get(self, object_key: str) -> LogicalObjectRecord | None:
        async with self._lock:
            return self._records.get(object_key)

    async def assert_writable(
        self,
        *,
        object_key: str,
        expected_size: int,
        expected_sha256: str,
    ) -> LogicalObjectRecord | None:
        async with self._lock:
            existing = self._records.get(object_key)
            if existing is None:
                return None
            if existing.status == LogicalKeyStatus.DELETED:
                raise StorageConflictError(
                    "Deleted logical object keys cannot be reused for new content."
                )
            if existing.byte_size != expected_size or existing.sha256 != expected_sha256:
                raise StorageConflictError(
                    "Logical object key is already bound to different content."
                )
            return existing

    async def record_active(self, stored: StoredObject) -> None:
        async with self._lock:
            existing = self._records.get(stored.locator.object_key)
            if existing is not None:
                if existing.status == LogicalKeyStatus.DELETED:
                    raise StorageConflictError("Deleted logical object keys cannot be reactivated.")
                if existing.byte_size != stored.byte_size or existing.sha256 != stored.sha256:
                    raise StorageConflictError(
                        "Logical object key is already bound to different content."
                    )
                return
            self._records[stored.locator.object_key] = LogicalObjectRecord(
                object_key=stored.locator.object_key,
                status=LogicalKeyStatus.ACTIVE,
                locator=stored.locator,
                byte_size=stored.byte_size,
                sha256=stored.sha256,
            )

    async def mark_deleted(self, object_key: str) -> None:
        async with self._lock:
            self._records[object_key] = LogicalObjectRecord(
                object_key=object_key,
                status=LogicalKeyStatus.DELETED,
            )
