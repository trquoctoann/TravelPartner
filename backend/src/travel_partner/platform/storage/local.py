from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import time
from collections.abc import AsyncIterable, AsyncIterator, Callable
from pathlib import Path
from uuid import uuid4

from travel_partner.core.storage import (
    DigestVerificationState,
    ObjectDownload,
    ObjectLocator,
    ObjectStat,
    SignedAccessUrl,
    StorageCapabilities,
    StorageConflictError,
    StorageError,
    StorageIntegrityError,
    StorageNotFoundError,
    StoragePermissionDeniedError,
    StorageProviderKind,
    StorageTooLargeError,
    StorageTransientError,
    StorageUnsupportedCapabilityError,
    StoredObject,
    validate_content_type,
    validate_expected_size,
    validate_opaque_object_key,
    validate_sha256_hex,
    verified_chunk_stream,
)

type StorageMetricObserver = Callable[[str, str, str, float], None]

_CHUNK_BYTES = 64 * 1024
_DEFAULT_CONTENT_TYPE = "application/octet-stream"


def _atomic_create_if_absent(staging_path: Path, final_path: Path) -> None:
    """Publish staged file atomically without overwriting any existing target file."""
    if sys.platform == "win32":
        # Windows os.rename uses MoveFileExW without REPLACE_EXISTING and raises FileExistsError.
        os.rename(staging_path, final_path)
    else:
        # POSIX os.link is atomic create-if-absent and fails with FileExistsError if present.
        os.link(staging_path, final_path)


def _hash_file_sync(path: Path, *, max_object_bytes: int) -> tuple[int, str]:
    hasher = hashlib.sha256()
    total = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            if total > max_object_bytes:
                raise StorageTooLargeError("Stored object exceeds maximum byte cap.")
            hasher.update(chunk)
    return total, hasher.hexdigest()


class LocalObjectStorage:
    """Private filesystem ObjectStorage adapter for local dev/test with atomic create-only."""

    def __init__(
        self,
        root_dir: Path,
        *,
        max_object_bytes: int = 10_000_000,
        namespace: str = "local",
        metric_observer: StorageMetricObserver | None = None,
    ) -> None:
        if max_object_bytes <= 0:
            raise ValueError("max_object_bytes must be positive.")
        if not namespace or namespace != namespace.strip():
            raise ValueError("namespace must be a non-empty canonical string.")
        # Resolve root path lazily without creating directories during app creation/OpenAPI export.
        self._root = root_dir.expanduser().resolve()
        self._objects_root = self._root / "objects"
        self._staging_root = self._root / ".staging"
        self._meta_root = self._root / ".meta"
        self._max_object_bytes = max_object_bytes
        self._namespace = namespace
        self._metric_observer = metric_observer
        self._capabilities = StorageCapabilities(
            supports_provider_versioning=False,
            supports_signed_urls=False,
            supports_conditional_create=True,
            supports_conditional_delete=False,
        )

    @property
    def provider(self) -> StorageProviderKind:
        return StorageProviderKind.LOCAL

    @property
    def capabilities(self) -> StorageCapabilities:
        return self._capabilities

    @property
    def namespace(self) -> str:
        return self._namespace

    def _observe(self, operation: str, outcome: str, started: float) -> None:
        if self._metric_observer is not None:
            self._metric_observer(
                self.provider.value,
                operation,
                outcome,
                max(0.0, time.perf_counter() - started),
            )

    def _assert_no_symlinks_in_hierarchy(self, target: Path, *, base: Path) -> None:
        if base.exists() and base.is_symlink():
            raise StoragePermissionDeniedError("Private storage root cannot be a symlink.")
        rel_parts = target.relative_to(base).parts
        cursor = base
        for part in rel_parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise StoragePermissionDeniedError(
                    "Symlinks are not permitted inside private storage."
                )

    def _resolve_object_path(self, object_key: str) -> Path:
        validated = validate_opaque_object_key(object_key)
        candidate = self._objects_root.joinpath(*validated.split("/"))
        self._assert_no_symlinks_in_hierarchy(candidate, base=self._root)
        resolved_objects = self._objects_root.resolve(strict=False)
        resolved_candidate = candidate.resolve(strict=False)
        try:
            common = os.path.commonpath([str(resolved_objects), str(resolved_candidate)])
        except ValueError as exc:
            raise StoragePermissionDeniedError("Object key escapes private storage root.") from exc
        if common != str(resolved_objects) or resolved_candidate == resolved_objects:
            raise StoragePermissionDeniedError("Object key escapes private storage root.")
        return candidate

    def _meta_path(self, object_key: str) -> Path:
        key_hash = hashlib.sha256(object_key.encode("utf-8")).hexdigest()
        return self._meta_root / f"{key_hash}.json"

    def _read_content_type_sync(self, object_key: str) -> str:
        meta_file = self._meta_path(object_key)
        if not meta_file.exists() or meta_file.is_symlink():
            return _DEFAULT_CONTENT_TYPE
        try:
            data = json.loads(meta_file.read_text(encoding="utf-8"))
            ct = data.get("content_type")
            if isinstance(ct, str) and ct:
                return ct
        except Exception:
            return _DEFAULT_CONTENT_TYPE
        return _DEFAULT_CONTENT_TYPE

    def _write_content_type_sync(self, object_key: str, content_type: str) -> None:
        self._meta_root.mkdir(parents=True, exist_ok=True)
        meta_file = self._meta_path(object_key)
        tmp_meta = self._meta_root / f".{uuid4().hex}.tmp"
        try:
            tmp_meta.write_text(
                json.dumps({"content_type": content_type}, separators=(",", ":")),
                encoding="utf-8",
            )
            os.replace(tmp_meta, meta_file)
        finally:
            tmp_meta.unlink(missing_ok=True)

    def _validate_locator(self, locator: ObjectLocator) -> Path:
        if locator.provider != StorageProviderKind.LOCAL:
            raise StorageConflictError("Locator provider does not match local storage adapter.")
        if locator.namespace != self._namespace:
            raise StorageConflictError("Locator namespace does not match local storage adapter.")
        if locator.provider_version is not None:
            raise StorageUnsupportedCapabilityError(
                "Local storage does not support provider object versioning."
            )
        return self._resolve_object_path(locator.object_key)

    async def put(
        self,
        *,
        object_key: str,
        stream: AsyncIterable[bytes],
        expected_size: int,
        expected_sha256: str,
        content_type: str,
    ) -> StoredObject:
        started = time.perf_counter()
        outcome = "error"
        staging_path: Path | None = None
        try:
            validated_key = validate_opaque_object_key(object_key)
            validated_size = validate_expected_size(
                expected_size, max_object_bytes=self._max_object_bytes
            )
            validated_sha = validate_sha256_hex(expected_sha256)
            validated_ct = validate_content_type(content_type)
            final_path = self._resolve_object_path(validated_key)

            await asyncio.to_thread(self._staging_root.mkdir, parents=True, exist_ok=True)
            staging_path = self._staging_root / f"{uuid4().hex}.part"

            hasher = hashlib.sha256()
            actual_size = 0
            # Spool attempt bytes to isolated .part file so partial uploads are never visible ready.
            with staging_path.open("wb") as handle:
                async for chunk in stream:
                    if not chunk:
                        continue
                    actual_size += len(chunk)
                    if actual_size > self._max_object_bytes:
                        raise StorageTooLargeError(
                            "Upload stream exceeded the configured maximum byte limit."
                        )
                    hasher.update(chunk)
                    await asyncio.to_thread(handle.write, chunk)
                await asyncio.to_thread(handle.flush)

            actual_sha = hasher.hexdigest()
            if actual_size != validated_size or actual_sha != validated_sha:
                raise StorageIntegrityError(
                    "Uploaded bytes did not match expected size or SHA-256 checksum."
                )

            staged = staging_path

            def _publish_sync() -> bool:
                self._assert_no_symlinks_in_hierarchy(final_path, base=self._root)
                final_path.parent.mkdir(parents=True, exist_ok=True)
                self._assert_no_symlinks_in_hierarchy(final_path, base=self._root)
                try:
                    _atomic_create_if_absent(staged, final_path)
                    return True
                except FileExistsError:
                    return False

            created = await asyncio.to_thread(_publish_sync)
            locator = ObjectLocator(
                provider=StorageProviderKind.LOCAL,
                namespace=self._namespace,
                object_key=validated_key,
                provider_version=None,
            )
            if created:
                await asyncio.to_thread(self._write_content_type_sync, validated_key, validated_ct)
                outcome = "success"
                return StoredObject(
                    locator=locator,
                    byte_size=actual_size,
                    sha256=actual_sha,
                    content_type=validated_ct,
                    digest_state=DigestVerificationState.SERVER_VERIFIED,
                )

            # Loser path: verify the existing winner bytes on disk before returning existing.
            try:
                winner_size, winner_sha = await asyncio.to_thread(
                    _hash_file_sync,
                    final_path,
                    max_object_bytes=self._max_object_bytes,
                )
            except FileNotFoundError as exc:
                raise StorageConflictError(
                    "Concurrent object creation state changed; retry put."
                ) from exc

            if winner_size != validated_size or winner_sha != validated_sha:
                outcome = "conflict"
                raise StorageConflictError(
                    "Object key already exists with different verified content."
                )

            winner_ct = await asyncio.to_thread(self._read_content_type_sync, validated_key)
            outcome = "existing"
            return StoredObject(
                locator=locator,
                byte_size=winner_size,
                sha256=winner_sha,
                content_type=winner_ct,
                digest_state=DigestVerificationState.SERVER_VERIFIED,
            )
        except StorageError:
            raise
        except OSError as exc:
            outcome = "transient_error"
            raise StorageTransientError("Local storage I/O operation failed.") from exc
        finally:
            if staging_path is not None:
                # Cleanup removes only this attempt's staging file, never any committed object.
                staging_path.unlink(missing_ok=True)
            self._observe("put", outcome, started)

    async def stat(self, locator: ObjectLocator) -> ObjectStat:
        started = time.perf_counter()
        outcome = "error"
        try:
            target = self._validate_locator(locator)
            try:
                st = await asyncio.to_thread(target.stat)
            except FileNotFoundError as exc:
                outcome = "not_found"
                raise StorageNotFoundError("Stored object was not found.") from exc
            if not target.is_file():
                outcome = "not_found"
                raise StorageNotFoundError("Stored object was not found.")
            ct = await asyncio.to_thread(self._read_content_type_sync, locator.object_key)
            outcome = "success"
            return ObjectStat(
                locator=locator,
                byte_size=st.st_size,
                content_type=ct,
                sha256=None,
                digest_state=DigestVerificationState.UNVERIFIED_METADATA,
                supports_provider_versioning=False,
            )
        except StorageError:
            raise
        except OSError as exc:
            outcome = "transient_error"
            raise StorageTransientError("Local storage stat operation failed.") from exc
        finally:
            self._observe("stat", outcome, started)

    async def download(
        self,
        locator: ObjectLocator,
        *,
        expected_size: int | None = None,
        expected_sha256: str | None = None,
    ) -> ObjectDownload:
        started = time.perf_counter()
        outcome = "error"
        try:
            target = self._validate_locator(locator)
            validated_sha = (
                validate_sha256_hex(expected_sha256) if expected_sha256 is not None else None
            )
            try:
                st = await asyncio.to_thread(target.stat)
            except FileNotFoundError as exc:
                outcome = "not_found"
                raise StorageNotFoundError("Stored object was not found.") from exc
            if not target.is_file():
                outcome = "not_found"
                raise StorageNotFoundError("Stored object was not found.")
            ct = await asyncio.to_thread(self._read_content_type_sync, locator.object_key)

            async def _raw_file_chunks() -> AsyncIterator[bytes]:
                handle = await asyncio.to_thread(target.open, "rb")
                try:
                    while True:
                        chunk = await asyncio.to_thread(handle.read, _CHUNK_BYTES)
                        if not chunk:
                            break
                        yield chunk
                finally:
                    await asyncio.to_thread(handle.close)

            verified = verified_chunk_stream(
                _raw_file_chunks(),
                max_object_bytes=self._max_object_bytes,
                expected_size=expected_size,
                expected_sha256=validated_sha,
            )
            outcome = "success"
            return ObjectDownload(
                locator=locator,
                byte_size=st.st_size,
                content_type=ct,
                expected_sha256=validated_sha,
                chunks=verified,
            )
        except StorageError:
            raise
        except OSError as exc:
            outcome = "transient_error"
            raise StorageTransientError("Local storage download failed.") from exc
        finally:
            self._observe("download", outcome, started)

    async def delete(
        self,
        locator: ObjectLocator,
        *,
        expected_object_key: str,
        expected_size: int,
        expected_sha256: str,
    ) -> None:
        started = time.perf_counter()
        outcome = "error"
        try:
            validated_key = validate_opaque_object_key(expected_object_key)
            validated_size = validate_expected_size(
                expected_size, max_object_bytes=self._max_object_bytes
            )
            validated_sha = validate_sha256_hex(expected_sha256)
            target = self._validate_locator(locator)
            if locator.object_key != validated_key:
                outcome = "conflict"
                raise StorageConflictError(
                    "Locator object_key does not match expected logical object_key."
                )

            try:
                actual_size, actual_sha = await asyncio.to_thread(
                    _hash_file_sync,
                    target,
                    max_object_bytes=self._max_object_bytes,
                )
            except FileNotFoundError:
                # Missing object delete is idempotent success.
                await asyncio.to_thread(self._meta_path(validated_key).unlink, missing_ok=True)
                outcome = "not_found_ok"
                return

            if actual_size != validated_size or actual_sha != validated_sha:
                outcome = "conflict"
                raise StorageConflictError(
                    "Stored object fingerprint does not match expected delete target."
                )

            await asyncio.to_thread(target.unlink, missing_ok=True)
            await asyncio.to_thread(self._meta_path(validated_key).unlink, missing_ok=True)
            outcome = "success"
        except StorageError:
            raise
        except OSError as exc:
            outcome = "transient_error"
            raise StorageTransientError("Local storage delete failed.") from exc
        finally:
            self._observe("delete", outcome, started)

    async def create_signed_read_url(
        self,
        locator: ObjectLocator,
        *,
        ttl_seconds: int | None = None,
    ) -> SignedAccessUrl:
        _ = (locator, ttl_seconds)
        raise StorageUnsupportedCapabilityError(
            "Local storage does not issue signed URLs; stream private objects through the API."
        )

    async def close(self) -> None:
        return None
