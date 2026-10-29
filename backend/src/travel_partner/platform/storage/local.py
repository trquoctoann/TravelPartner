from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import os
import stat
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
_WIN32_REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)


def _is_link_or_reparse(path: Path) -> bool:
    """Detect POSIX/Windows symlinks, Windows junctions, and any NTFS reparse point."""
    try:
        if path.is_symlink():
            return True
    except OSError:
        pass
    is_junction_fn = getattr(path, "is_junction", None)
    if callable(is_junction_fn):
        try:
            if is_junction_fn():
                return True
        except OSError:
            pass
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    if sys.platform == "win32":
        attrs = getattr(st, "st_file_attributes", 0)
        reparse_tag = getattr(st, "st_reparse_tag", 0)
        if bool(attrs & _WIN32_REPARSE_ATTR) or reparse_tag != 0:
            return True
    return False


def _normalize_win32_device_path(raw: str) -> str:
    """Normalize GetFinalPathNameByHandleW output for case-folded Windows path comparison."""
    cleaned = raw
    if cleaned.startswith("\\\\?\\UNC\\"):
        cleaned = "\\\\" + cleaned[8:]
    elif cleaned.startswith("\\\\?\\"):
        cleaned = cleaned[4:]
    return os.path.normcase(os.path.normpath(cleaned))


def _get_win32_final_path_for_fd(fd: int) -> str:
    """Resolve the kernel-canonical path of an already-open Windows file descriptor."""
    if sys.platform == "win32":
        import ctypes
        import msvcrt

        handle = msvcrt.get_osfhandle(fd)
        kernel32 = ctypes.windll.kernel32
        func = kernel32.GetFinalPathNameByHandleW
        func.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32]
        func.restype = ctypes.c_uint32
        buf_len = 512
        for _ in range(4):
            buf = ctypes.create_unicode_buffer(buf_len)
            needed = func(ctypes.c_void_p(handle), buf, buf_len, 0)
            if needed == 0:
                raise OSError("GetFinalPathNameByHandleW failed for open storage handle.")
            if needed < buf_len:
                return _normalize_win32_device_path(buf.value)
            buf_len = needed + 1
        raise OSError("GetFinalPathNameByHandleW exceeded maximum path buffer size.")
    raise RuntimeError("_get_win32_final_path_for_fd is Windows-only.")


def _normalize_comparable_path(path: Path) -> str:
    """Normalize a resolved path for cross-platform containment checks (handles Win32 \\\\?\\)."""
    raw = str(path)
    if sys.platform == "win32":
        return _normalize_win32_device_path(raw)
    return os.path.normpath(raw)


def _atomic_create_if_absent(staging_path: Path, final_path: Path) -> None:
    """Publish staged file atomically without overwriting any existing target file."""
    if sys.platform == "win32":
        # Windows os.rename uses MoveFileExW without REPLACE_EXISTING and raises FileExistsError.
        os.rename(staging_path, final_path)
    else:
        # POSIX os.link is atomic create-if-absent and fails with FileExistsError if present.
        os.link(staging_path, final_path)


def _hash_open_handle(handle: io.BufferedReader, *, max_object_bytes: int) -> tuple[int, str]:
    hasher = hashlib.sha256()
    total = 0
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
    """Private filesystem ObjectStorage adapter with injective keys and strict root containment."""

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
        # Keep un-resolved configured root path so a root junction/symlink is detected on access.
        self._configured_root = root_dir.expanduser()
        self._root = self._configured_root.resolve(strict=False)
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

    def _key_digest(self, object_key: str) -> str:
        """Compute lowercase SHA-256 hex key digest for case-safe injective physical storage."""
        return hashlib.sha256(object_key.encode("utf-8")).hexdigest()

    def _assert_contained_and_no_links(self, target: Path, *, expected_subdir: Path) -> None:
        """Verify root, subdir, and every component to target contain no symlinks or junctions."""
        if _is_link_or_reparse(self._configured_root) or _is_link_or_reparse(self._root):
            raise StoragePermissionDeniedError(
                "Private storage root cannot be a symlink or junction."
            )

        resolved_root = self._root.resolve(strict=False)
        try:
            rel_parts = target.relative_to(self._root).parts
        except ValueError:
            raise StoragePermissionDeniedError(
                "Target path escapes private storage root."
            ) from None
        if not rel_parts:
            raise StoragePermissionDeniedError("Target path cannot equal private storage root.")

        cursor = self._root
        for part in rel_parts:
            cursor = cursor / part
            if _is_link_or_reparse(cursor):
                raise StoragePermissionDeniedError(
                    "Symlinks and junctions are not permitted inside private storage."
                )

        # Anchor containment strictly to resolved_root (never to a potentially redirected subdir).
        expected_resolved_subdir = resolved_root / expected_subdir.relative_to(self._root)
        actual_resolved_subdir = expected_subdir.resolve(strict=False)
        resolved_target = target.resolve(strict=False)

        norm_expected_subdir = _normalize_comparable_path(expected_resolved_subdir)
        norm_actual_subdir = _normalize_comparable_path(actual_resolved_subdir)
        norm_target = _normalize_comparable_path(resolved_target)

        if norm_actual_subdir != norm_expected_subdir:
            raise StoragePermissionDeniedError(
                "Private storage subdirectory resolved outside private storage root."
            )
        try:
            common = os.path.commonpath([norm_expected_subdir, norm_target])
        except ValueError:
            raise StoragePermissionDeniedError(
                "Object path escapes private storage root."
            ) from None
        if common != norm_expected_subdir or norm_target == norm_expected_subdir:
            raise StoragePermissionDeniedError("Object path escapes private storage root.")

    def _resolve_object_path(self, object_key: str) -> Path:
        validated = validate_opaque_object_key(object_key)
        # Injective lowercase hex sharding prevents case-insensitive aliasing (e.g. ObjectA vs
        # objecta on Windows/macOS), reserved device names, and MAX_PATH collisions.
        digest = self._key_digest(validated)
        candidate = self._objects_root / digest[:2] / f"{digest}.blob"
        self._assert_contained_and_no_links(candidate, expected_subdir=self._objects_root)
        return candidate

    def _meta_path(self, object_key: str) -> Path:
        digest = self._key_digest(object_key)
        candidate = self._meta_root / f"{digest}.json"
        self._assert_contained_and_no_links(candidate, expected_subdir=self._meta_root)
        return candidate

    def _open_contained_file_sync(
        self,
        target: Path,
        *,
        expected_subdir: Path,
    ) -> tuple[io.BufferedReader, os.stat_result]:
        """Validate containment and open a bound regular-file handle verified against the root."""
        self._assert_contained_and_no_links(target, expected_subdir=expected_subdir)
        rel_parts = target.relative_to(self._root).parts
        fd: int

        if sys.platform != "win32" and hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY"):
            # POSIX: walk every component with O_NOFOLLOW + dir_fd to block directory swaps.
            dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            file_flags = os.O_RDONLY | os.O_NOFOLLOW
            dir_fd = os.open(self._root, dir_flags)
            try:
                for dir_part in rel_parts[:-1]:
                    next_fd = os.open(dir_part, dir_flags, dir_fd=dir_fd)
                    os.close(dir_fd)
                    dir_fd = next_fd
                fd = os.open(rel_parts[-1], file_flags, dir_fd=dir_fd)
            except OSError as exc:
                if isinstance(exc, FileNotFoundError):
                    raise
                if exc.errno in {getattr(os, "ELOOP", 40), getattr(os, "ENOTDIR", 20)}:
                    raise StoragePermissionDeniedError(
                        "Symlinks are not permitted inside private storage."
                    ) from None
                raise
            finally:
                os.close(dir_fd)
        else:
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            try:
                fd = os.open(target, flags)
            except PermissionError:
                if target.is_dir():
                    raise StorageNotFoundError("Stored object was not found.") from None
                raise

        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise StorageNotFoundError("Stored object was not found.")
            if sys.platform == "win32":
                # Verify the kernel-canonical path of the ALREADY-OPEN handle stays inside root.
                actual_handle_path = _get_win32_final_path_for_fd(fd)
                canonical_root = self._root.resolve(strict=True)
                canonical_subdir = canonical_root / expected_subdir.relative_to(self._root)
                expected_prefix = _normalize_win32_device_path(str(canonical_subdir))
                try:
                    common = os.path.commonpath([expected_prefix, actual_handle_path])
                except ValueError:
                    raise StoragePermissionDeniedError(
                        "Opened storage handle escaped private storage root."
                    ) from None
                if common != expected_prefix or actual_handle_path == expected_prefix:
                    raise StoragePermissionDeniedError(
                        "Opened storage handle escaped private storage root."
                    )
            handle = os.fdopen(fd, "rb")
        except Exception:
            with contextlib.suppress(OSError):
                os.close(fd)
            raise
        return handle, st

    def _read_content_type_sync(self, object_key: str) -> str:
        meta_file = self._meta_path(object_key)
        try:
            handle, _ = self._open_contained_file_sync(meta_file, expected_subdir=self._meta_root)
        except FileNotFoundError, StorageNotFoundError:
            return _DEFAULT_CONTENT_TYPE
        except StoragePermissionDeniedError:
            raise
        except OSError:
            return _DEFAULT_CONTENT_TYPE
        try:
            with handle:
                data = json.loads(handle.read().decode("utf-8"))
                ct = data.get("content_type")
                if isinstance(ct, str) and ct:
                    return ct
        except Exception:
            return _DEFAULT_CONTENT_TYPE
        return _DEFAULT_CONTENT_TYPE

    def _write_content_type_sync(self, object_key: str, content_type: str) -> None:
        meta_file = self._meta_path(object_key)
        self._meta_root.mkdir(parents=True, exist_ok=True)
        self._assert_contained_and_no_links(meta_file, expected_subdir=self._meta_root)
        tmp_meta = self._meta_root / f".{uuid4().hex}.tmp"
        self._assert_contained_and_no_links(tmp_meta, expected_subdir=self._meta_root)
        try:
            tmp_meta.write_text(
                json.dumps(
                    {"content_type": content_type, "object_key": object_key},
                    separators=(",", ":"),
                ),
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

            def _prepare_staging_sync() -> Path:
                candidate_staging = self._staging_root / f"{uuid4().hex}.part"
                self._assert_contained_and_no_links(
                    candidate_staging, expected_subdir=self._staging_root
                )
                self._staging_root.mkdir(parents=True, exist_ok=True)
                self._assert_contained_and_no_links(
                    candidate_staging, expected_subdir=self._staging_root
                )
                return candidate_staging

            staging_path = await asyncio.to_thread(_prepare_staging_sync)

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
                self._assert_contained_and_no_links(final_path, expected_subdir=self._objects_root)
                final_path.parent.mkdir(parents=True, exist_ok=True)
                self._assert_contained_and_no_links(final_path, expected_subdir=self._objects_root)
                self._assert_contained_and_no_links(staged, expected_subdir=self._staging_root)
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

            # Loser path: verify the existing winner bytes through a containment-verified handle.
            def _verify_winner_sync() -> tuple[int, str]:
                winner_handle, _ = self._open_contained_file_sync(
                    final_path, expected_subdir=self._objects_root
                )
                with winner_handle:
                    return _hash_open_handle(
                        winner_handle,
                        max_object_bytes=self._max_object_bytes,
                    )

            try:
                winner_size, winner_sha = await asyncio.to_thread(_verify_winner_sync)
            except FileNotFoundError, StorageNotFoundError:
                raise StorageConflictError(
                    "Concurrent object creation state changed; retry put."
                ) from None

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
        except OSError:
            outcome = "transient_error"
            raise StorageTransientError("Local storage I/O operation failed.") from None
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

            def _stat_contained_sync() -> os.stat_result:
                handle, st = self._open_contained_file_sync(
                    target, expected_subdir=self._objects_root
                )
                handle.close()
                return st

            try:
                st = await asyncio.to_thread(_stat_contained_sync)
            except FileNotFoundError, StorageNotFoundError:
                outcome = "not_found"
                raise StorageNotFoundError("Stored object was not found.") from None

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
        except OSError:
            outcome = "transient_error"
            raise StorageTransientError("Local storage stat operation failed.") from None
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
        bound_handle: io.BufferedReader | None = None
        try:
            target = self._validate_locator(locator)
            validated_sha = (
                validate_sha256_hex(expected_sha256) if expected_sha256 is not None else None
            )
            # Eagerly open and verify the handle before returning ObjectDownload so later
            # directory/junction swaps cannot redirect stream reads outside private storage.
            try:
                opened_handle, st = await asyncio.to_thread(
                    self._open_contained_file_sync,
                    target,
                    expected_subdir=self._objects_root,
                )
            except FileNotFoundError, StorageNotFoundError:
                outcome = "not_found"
                raise StorageNotFoundError("Stored object was not found.") from None

            bound_handle = opened_handle
            ct = await asyncio.to_thread(self._read_content_type_sync, locator.object_key)
            stream_handle = opened_handle
            bound_handle = None

            async def _raw_file_chunks() -> AsyncIterator[bytes]:
                try:
                    while True:
                        chunk = await asyncio.to_thread(stream_handle.read, _CHUNK_BYTES)
                        if not chunk:
                            break
                        yield chunk
                except OSError:
                    raise StorageTransientError(
                        "Local storage stream read failed transiently."
                    ) from None
                finally:
                    await asyncio.to_thread(stream_handle.close)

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
            if bound_handle is not None:
                await asyncio.to_thread(bound_handle.close)
            raise
        except OSError:
            if bound_handle is not None:
                await asyncio.to_thread(bound_handle.close)
            outcome = "transient_error"
            raise StorageTransientError("Local storage download failed.") from None
        except Exception:
            if bound_handle is not None:
                await asyncio.to_thread(bound_handle.close)
            raise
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

            def _verify_for_delete_sync() -> tuple[int, str]:
                handle, _ = self._open_contained_file_sync(
                    target, expected_subdir=self._objects_root
                )
                with handle:
                    return _hash_open_handle(
                        handle,
                        max_object_bytes=self._max_object_bytes,
                    )

            try:
                actual_size, actual_sha = await asyncio.to_thread(_verify_for_delete_sync)
            except FileNotFoundError, StorageNotFoundError:
                # Missing object delete is idempotent success.
                meta_path = self._meta_path(validated_key)
                await asyncio.to_thread(meta_path.unlink, missing_ok=True)
                outcome = "not_found_ok"
                return
            except StorageTooLargeError:
                outcome = "conflict"
                raise StorageConflictError(
                    "Stored object fingerprint does not match expected delete target."
                ) from None

            if actual_size != validated_size or actual_sha != validated_sha:
                outcome = "conflict"
                raise StorageConflictError(
                    "Stored object fingerprint does not match expected delete target."
                )

            def _unlink_contained_sync() -> None:
                self._assert_contained_and_no_links(target, expected_subdir=self._objects_root)
                target.unlink(missing_ok=True)
                meta_path = self._meta_path(validated_key)
                meta_path.unlink(missing_ok=True)

            await asyncio.to_thread(_unlink_contained_sync)
            outcome = "success"
        except StorageError:
            raise
        except OSError:
            outcome = "transient_error"
            raise StorageTransientError("Local storage delete failed.") from None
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
