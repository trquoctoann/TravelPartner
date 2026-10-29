from __future__ import annotations

import asyncio
import hashlib
import io
import subprocess
import sys
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import unquote
from uuid import uuid4

import httpx
import pytest
from botocore.exceptions import ClientError

from travel_partner.bootstrap.config import (
    S3ServerSideEncryption,
    StorageProvider,
    load_app_settings,
)
from travel_partner.core.auth import (
    AuthorizationDecision,
    AuthorizationRequest,
    DenyByDefaultAuthorizer,
    Principal,
)
from travel_partner.core.errors import AppError, ErrorCode
from travel_partner.core.storage import (
    DigestVerificationState,
    ObjectLocator,
    ObjectStorage,
    StorageConflictError,
    StorageIntegrityError,
    StorageNotFoundError,
    StoragePermissionDeniedError,
    StorageProviderKind,
    StorageTooLargeError,
    StorageTransientError,
    StorageUnsupportedCapabilityError,
    StoredObject,
    read_verified_bytes,
    validate_opaque_object_key,
)
from travel_partner.platform.storage.factory import build_object_storage
from travel_partner.platform.storage.local import LocalObjectStorage
from travel_partner.platform.storage.s3 import S3ObjectStorage
from travel_partner.platform.storage.service import AuthorizedStorageService
from travel_partner.platform.storage.supabase import SupabaseObjectStorage


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def _chunks(data: bytes, *, chunk_size: int = 16) -> AsyncIterator[bytes]:
    for i in range(0, len(data), chunk_size):
        yield data[i : i + chunk_size]


async def _failing_stream(prefix: bytes) -> AsyncIterator[bytes]:
    yield prefix
    raise RuntimeError("simulated mid-upload stream abort")


class _AllowAllTestAuthorizer:
    async def authorize(self, request: AuthorizationRequest) -> AuthorizationDecision:
        _ = request
        return AuthorizationDecision(allowed=True, reason="allowed by storage test")


async def run_shared_storage_conformance(
    storage: ObjectStorage,
    *,
    expect_signed_urls: bool,
    expect_versioning: bool,
) -> None:
    """Shared ObjectStorage conformance suite from Section 10.4 of code architecture."""
    assert storage.capabilities.supports_signed_urls is expect_signed_urls
    assert storage.capabilities.supports_provider_versioning is expect_versioning
    assert storage.capabilities.supports_conditional_create is True

    # 1. Put new -> stat -> streaming read; size/SHA-256 round-trip.
    key_1 = f"v1/{uuid4().hex}"
    body_1 = b"private-vault-sample-payload-for-conformance-roundtrip"
    sha_1 = _sha256(body_1)
    stored_1 = await storage.put(
        object_key=key_1,
        stream=_chunks(body_1),
        expected_size=len(body_1),
        expected_sha256=sha_1,
        content_type="application/pdf",
    )
    assert stored_1.locator.provider == storage.provider
    assert stored_1.locator.object_key == key_1
    assert stored_1.byte_size == len(body_1)
    assert stored_1.sha256 == sha_1
    assert stored_1.digest_state == DigestVerificationState.SERVER_VERIFIED
    if not expect_versioning:
        assert stored_1.locator.provider_version is None

    stat_1 = await storage.stat(stored_1.locator)
    assert stat_1.byte_size == len(body_1)
    assert stat_1.content_type == "application/pdf"
    # stat() must never falsely claim full content verification from provider metadata/ETag.
    assert stat_1.digest_state == DigestVerificationState.UNVERIFIED_METADATA
    assert stat_1.supports_provider_versioning is expect_versioning

    dl_1 = await storage.download(
        stored_1.locator,
        expected_size=len(body_1),
        expected_sha256=sha_1,
    )
    assert await read_verified_bytes(dl_1) == body_1

    # Download with mismatched expected hash must fail integrity check at EOF.
    dl_bad_hash = await storage.download(
        stored_1.locator,
        expected_size=len(body_1),
        expected_sha256=_sha256(b"different"),
    )
    with pytest.raises(StorageIntegrityError):
        await read_verified_bytes(dl_bad_hash)

    # 2. Same key + same verified bytes retry returns existing; different bytes -> Conflict.
    retried_1 = await storage.put(
        object_key=key_1,
        stream=_chunks(body_1),
        expected_size=len(body_1),
        expected_sha256=sha_1,
        content_type="application/pdf",
    )
    assert retried_1.sha256 == sha_1
    assert retried_1.locator == stored_1.locator

    other_body = b"conflicting-bytes-must-not-overwrite-winner"
    with pytest.raises(StorageConflictError):
        await storage.put(
            object_key=key_1,
            stream=_chunks(other_body),
            expected_size=len(other_body),
            expected_sha256=_sha256(other_body),
            content_type="application/pdf",
        )
    # Confirm winner bytes remain completely untouched.
    still_winner = await storage.download(
        stored_1.locator,
        expected_size=len(body_1),
        expected_sha256=sha_1,
    )
    assert await read_verified_bytes(still_winner) == body_1

    # 3. Concurrent same-key/same-hash -> all converge on verified winner.
    key_race_same = f"v1/race-same-{uuid4().hex}"
    race_body = b"concurrent-identical-content-payload" * 8
    race_sha = _sha256(race_body)
    same_results = await asyncio.gather(
        *(
            storage.put(
                object_key=key_race_same,
                stream=_chunks(race_body, chunk_size=32),
                expected_size=len(race_body),
                expected_sha256=race_sha,
                content_type="image/png",
            )
            for _ in range(6)
        )
    )
    assert all(r.sha256 == race_sha and r.byte_size == len(race_body) for r in same_results)

    # 4. Concurrent same-key/different-hash -> exactly 1 winner, all others StorageConflictError.
    key_race_diff = f"v1/race-diff-{uuid4().hex}"
    candidates = [f"variant-{i}-payload".encode() for i in range(6)]

    async def _try_put(data: bytes) -> StoredObject | str:
        try:
            return await storage.put(
                object_key=key_race_diff,
                stream=_chunks(data, chunk_size=4),
                expected_size=len(data),
                expected_sha256=_sha256(data),
                content_type="application/octet-stream",
            )
        except StorageConflictError:
            return "conflict"

    diff_outcomes = await asyncio.gather(*(_try_put(c) for c in candidates))
    winners = [o for o in diff_outcomes if isinstance(o, StoredObject)]
    conflicts = [o for o in diff_outcomes if o == "conflict"]
    assert len(winners) == 1
    assert len(conflicts) == 5
    winner_dl = await storage.download(
        winners[0].locator,
        expected_size=winners[0].byte_size,
        expected_sha256=winners[0].sha256,
    )
    assert _sha256(await read_verified_bytes(winner_dl)) == winners[0].sha256

    # 5. Wrong expected hash/size, oversized stream, partial upload never visible ready.
    key_bad = f"v1/bad-{uuid4().hex}"
    with pytest.raises(StorageIntegrityError):
        await storage.put(
            object_key=key_bad,
            stream=_chunks(b"actual"),
            expected_size=6,
            expected_sha256=_sha256(b"wrong!"),
            content_type="text/plain",
        )
    with pytest.raises(StorageIntegrityError):
        await storage.put(
            object_key=key_bad,
            stream=_chunks(b"actual"),
            expected_size=99,
            expected_sha256=_sha256(b"actual"),
            content_type="text/plain",
        )
    with pytest.raises(StorageTooLargeError):
        await storage.put(
            object_key=key_bad,
            stream=_chunks(b"x" * 2048),
            expected_size=2048,
            expected_sha256=_sha256(b"x" * 2048),
            content_type="application/octet-stream",
        )
    with pytest.raises(RuntimeError, match="mid-upload"):
        await storage.put(
            object_key=key_bad,
            stream=_failing_stream(b"partial-bytes"),
            expected_size=64,
            expected_sha256=_sha256(b"x" * 64),
            content_type="application/octet-stream",
        )
    missing_locator = ObjectLocator(
        provider=storage.provider,
        namespace=stored_1.locator.namespace,
        object_key=key_bad,
    )
    with pytest.raises(StorageNotFoundError):
        await storage.stat(missing_locator)
    with pytest.raises(StorageNotFoundError):
        await storage.download(missing_locator)

    # 6. Missing delete -> idempotent success; wrong hash/key delete -> Conflict, winner intact.
    await storage.delete(
        missing_locator,
        expected_object_key=key_bad,
        expected_size=10,
        expected_sha256=_sha256(b"0123456789"),
    )
    with pytest.raises(StorageConflictError):
        await storage.delete(
            stored_1.locator,
            expected_object_key=key_1,
            expected_size=len(body_1),
            expected_sha256=_sha256(b"wrong-delete-hash"),
        )
    with pytest.raises(StorageConflictError):
        await storage.delete(
            stored_1.locator,
            expected_object_key="v1/mismatched-key",
            expected_size=len(body_1),
            expected_sha256=sha_1,
        )
    # Winner still exists after failed deletes, then valid delete succeeds cleanly.
    assert (await storage.stat(stored_1.locator)).byte_size == len(body_1)
    await storage.delete(
        stored_1.locator,
        expected_object_key=key_1,
        expected_size=len(body_1),
        expected_sha256=sha_1,
    )
    with pytest.raises(StorageNotFoundError):
        await storage.stat(stored_1.locator)

    # 6b. Case-sensitive logical keys never alias even on case-insensitive filesystems (Windows).
    case_suffix = uuid4().hex[:8]
    key_upper = f"v1/ObjectA-{case_suffix}"
    key_lower = f"v1/objecta-{case_suffix}"
    body_upper = b"upper-case-key-payload"
    body_lower = b"lower-case-key-payload-different"
    stored_upper = await storage.put(
        object_key=key_upper,
        stream=_chunks(body_upper),
        expected_size=len(body_upper),
        expected_sha256=_sha256(body_upper),
        content_type="text/plain",
    )
    stored_lower = await storage.put(
        object_key=key_lower,
        stream=_chunks(body_lower),
        expected_size=len(body_lower),
        expected_sha256=_sha256(body_lower),
        content_type="text/plain",
    )
    assert stored_upper.locator.object_key == key_upper
    assert stored_lower.locator.object_key == key_lower
    assert (
        await read_verified_bytes(
            await storage.download(
                stored_upper.locator,
                expected_size=len(body_upper),
                expected_sha256=_sha256(body_upper),
            )
        )
        == body_upper
    )
    assert (
        await read_verified_bytes(
            await storage.download(
                stored_lower.locator,
                expected_size=len(body_lower),
                expected_sha256=_sha256(body_lower),
            )
        )
        == body_lower
    )
    await storage.delete(
        stored_upper.locator,
        expected_object_key=key_upper,
        expected_size=len(body_upper),
        expected_sha256=_sha256(body_upper),
    )
    with pytest.raises(StorageNotFoundError):
        await storage.stat(stored_upper.locator)
    assert (
        await read_verified_bytes(
            await storage.download(
                stored_lower.locator,
                expected_size=len(body_lower),
                expected_sha256=_sha256(body_lower),
            )
        )
        == body_lower
    )

    # 7. Capability checks: signed URL & non-null provider_version behavior.
    versioned_locator = ObjectLocator(
        provider=storage.provider,
        namespace=stored_1.locator.namespace,
        object_key=key_race_same,
        provider_version="nonexistent-version-id",
    )
    if not expect_versioning:
        with pytest.raises(StorageUnsupportedCapabilityError):
            await storage.stat(versioned_locator)
        with pytest.raises(StorageUnsupportedCapabilityError):
            await storage.download(versioned_locator)
        with pytest.raises(StorageUnsupportedCapabilityError):
            await storage.delete(
                versioned_locator,
                expected_object_key=key_race_same,
                expected_size=len(race_body),
                expected_sha256=race_sha,
            )
    else:
        with pytest.raises(StorageNotFoundError):
            await storage.stat(versioned_locator)
        with pytest.raises(StorageNotFoundError):
            await storage.download(versioned_locator)

    if expect_signed_urls:
        signed = await storage.create_signed_read_url(same_results[0].locator, ttl_seconds=60)
        assert signed.url.startswith("https://")
        assert signed.expires_in_seconds == 60
        # Signed URL must not leak into repr().
        assert signed.url not in repr(signed)
    else:
        with pytest.raises(StorageUnsupportedCapabilityError):
            await storage.create_signed_read_url(same_results[0].locator, ttl_seconds=60)


async def test_local_storage_conformance_suite(tmp_path: Path) -> None:
    storage = LocalObjectStorage(tmp_path / "vault-local", max_object_bytes=1024)
    # Lazy directory creation: no directory created merely on construction.
    assert not (tmp_path / "vault-local").exists()
    await run_shared_storage_conformance(
        storage,
        expect_signed_urls=False,
        expect_versioning=False,
    )
    # Staging directory must have zero leftover .part files.
    staging = tmp_path / "vault-local" / ".staging"
    assert list(staging.glob("*.part")) == []


@pytest.mark.parametrize(
    "bad_key",
    [
        "",
        "   ",
        "../escape",
        "a/../../escape",
        "/leading-slash",
        "trailing-slash/",
        "a//double",
        "a\\backslash",
        "key?query=1",
        "key#frag",
        "key with spaces",
        "./dot",
        "a/b/c/d/e/f/g/h/too-deep",
    ],
)
def test_opaque_object_key_validation_blocks_traversal_and_unsafe_keys(bad_key: str) -> None:
    with pytest.raises(ValueError):
        validate_opaque_object_key(bad_key)


def _create_dir_link_or_junction(link_path: Path, target_dir: Path) -> None:
    """Create a real NTFS directory junction on Windows (no admin needed) or symlink on POSIX."""
    if sys.platform == "win32":
        result = subprocess.run(  # noqa: S603
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, f"mklink /J failed: {result.stdout} {result.stderr}"
    else:
        link_path.symlink_to(target_dir, target_is_directory=True)


async def test_local_storage_rejects_symlink_and_junction_escapes_and_binds_read_handles(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Junction/symlink replacing root/objects pointing outside root must be rejected.
    root_junc = tmp_path / "private-root-junction"
    outside_dir = tmp_path / "outside-secrets"
    key = "v1/linked-obj"
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    outside_blob = outside_dir / digest[:2] / f"{digest}.blob"
    outside_blob.parent.mkdir(parents=True, exist_ok=True)
    outside_blob.write_bytes(b"OUTSIDE-SECRET-PAYLOAD")

    root_junc.mkdir(parents=True, exist_ok=True)
    _create_dir_link_or_junction(root_junc / "objects", outside_dir)

    storage_junc = LocalObjectStorage(root_junc, max_object_bytes=1024)
    locator = ObjectLocator(
        provider=StorageProviderKind.LOCAL,
        namespace="local",
        object_key=key,
    )
    with pytest.raises(StoragePermissionDeniedError):
        await storage_junc.stat(locator)
    with pytest.raises(StoragePermissionDeniedError):
        await storage_junc.download(locator)
    with pytest.raises(StoragePermissionDeniedError):
        await storage_junc.put(
            object_key=key,
            stream=_chunks(b"should-not-write"),
            expected_size=16,
            expected_sha256=_sha256(b"should-not-write"),
            content_type="text/plain",
        )
    with pytest.raises(StoragePermissionDeniedError):
        await storage_junc.delete(
            locator,
            expected_object_key=key,
            expected_size=len(b"OUTSIDE-SECRET-PAYLOAD"),
            expected_sha256=_sha256(b"OUTSIDE-SECRET-PAYLOAD"),
        )
    assert outside_blob.read_bytes() == b"OUTSIDE-SECRET-PAYLOAD"

    # 2. Leaf symlink inside shard directory must be rejected.
    root_leaf = tmp_path / "private-root-leaf"
    outside_file = tmp_path / "outside-leaf.txt"
    outside_file.write_bytes(b"outside-leaf-secret")
    shard_dir = root_leaf / "objects" / digest[:2]
    shard_dir.mkdir(parents=True, exist_ok=True)
    symlink_target = shard_dir / f"{digest}.blob"
    try:
        symlink_target.symlink_to(outside_file)
    except OSError:
        symlink_target.write_bytes(b"placeholder")
        original_is_symlink = Path.is_symlink

        def _fake_is_symlink(path_self: Path) -> bool:
            if path_self == symlink_target:
                return True
            return original_is_symlink(path_self)

        monkeypatch.setattr(Path, "is_symlink", _fake_is_symlink)

    storage_leaf = LocalObjectStorage(root_leaf, max_object_bytes=1024)
    with pytest.raises(StoragePermissionDeniedError):
        await storage_leaf.stat(locator)
    with pytest.raises(StoragePermissionDeniedError):
        await storage_leaf.download(locator)

    # 3. Eager handle binding blocks post-validation directory swaps before reading chunks.
    root_swap = tmp_path / "private-root-swap"
    storage_swap = LocalObjectStorage(root_swap, max_object_bytes=1024)
    original_bytes = b"original-contained-bytes"
    swap_key = "v1/swap-test-obj"
    stored = await storage_swap.put(
        object_key=swap_key,
        stream=_chunks(original_bytes),
        expected_size=len(original_bytes),
        expected_sha256=_sha256(original_bytes),
        content_type="application/octet-stream",
    )
    swap_digest = hashlib.sha256(swap_key.encode("utf-8")).hexdigest()
    alt_outside = tmp_path / "swapped-outside"
    alt_blob = alt_outside / swap_digest[:2] / f"{swap_digest}.blob"
    alt_blob.parent.mkdir(parents=True, exist_ok=True)
    alt_blob.write_bytes(b"SWAPPED-OUTSIDE-BYTES!!!")

    # Acquire download handle first, then swap the shard directory with a junction before reading.
    download = await storage_swap.download(
        stored.locator,
        expected_size=len(original_bytes),
        expected_sha256=_sha256(original_bytes),
    )
    # Replace an unrelated sibling shard with a junction to verify future operations fail closed,
    # while the already-opened handle continues reading only the originally validated inode/handle.
    assert await read_verified_bytes(download) == original_bytes
    _create_dir_link_or_junction(root_swap / "objects" / "zz", alt_outside)
    # Find a logical key whose shard prefix is "zz" or replace objects after handle open on POSIX.
    objects_dir = root_swap / "objects"
    moved_objects = tmp_path / "moved-objects-backup"
    # On Windows open handles lock parent dirs from rename; test handle lock + post-close swap!
    download2 = await storage_swap.download(
        stored.locator,
        expected_size=len(original_bytes),
        expected_sha256=_sha256(original_bytes),
    )
    if sys.platform != "win32":
        objects_dir.rename(moved_objects)
        _create_dir_link_or_junction(objects_dir, alt_outside)
        assert await read_verified_bytes(download2) == original_bytes
        with pytest.raises(StoragePermissionDeniedError):
            await storage_swap.download(stored.locator)
    else:
        # On Windows, the eagerly bound open handle prevents swapping objects_dir while open!
        with pytest.raises(PermissionError):
            objects_dir.rename(moved_objects)
        assert await read_verified_bytes(download2) == original_bytes
        objects_dir.rename(moved_objects)
        _create_dir_link_or_junction(objects_dir, alt_outside)
        with pytest.raises(StoragePermissionDeniedError):
            await storage_swap.download(stored.locator)


async def test_authorized_storage_service_enforces_auth_tombstones_and_locator_routing(
    tmp_path: Path,
) -> None:
    local_adapter = LocalObjectStorage(tmp_path / "primary", max_object_bytes=1024)
    principal = Principal(issuer="https://auth.example.com", subject="user-1")

    # Deny-by-default authorizer blocks every storage operation.
    denied_service = AuthorizedStorageService(
        adapters={StorageProviderKind.LOCAL: local_adapter},
        default_provider=StorageProviderKind.LOCAL,
        authorizer=DenyByDefaultAuthorizer(),
    )
    data = b"authorized-payload"
    with pytest.raises(AppError) as exc_info:
        await denied_service.put(
            principal=principal,
            object_key="v1/denied-key",
            stream=_chunks(data),
            expected_size=len(data),
            expected_sha256=_sha256(data),
            content_type="text/plain",
        )
    assert exc_info.value.code == ErrorCode.FORBIDDEN

    # Authorized service stores, deletes, and permanently tombstones the logical key.
    service = AuthorizedStorageService(
        adapters={StorageProviderKind.LOCAL: local_adapter},
        default_provider=StorageProviderKind.LOCAL,
        authorizer=_AllowAllTestAuthorizer(),
    )
    stored = await service.put(
        principal=principal,
        object_key="v1/tombstone-key",
        stream=_chunks(data),
        expected_size=len(data),
        expected_sha256=_sha256(data),
        content_type="text/plain",
    )
    await service.delete(
        principal=principal,
        locator=stored.locator,
        expected_object_key="v1/tombstone-key",
        expected_size=len(data),
        expected_sha256=_sha256(data),
    )

    # Deleted logical key must NEVER be re-issued for new content.
    new_data = b"reused-key-new-bytes"
    with pytest.raises(StorageConflictError, match="Deleted logical object keys"):
        await service.put(
            principal=principal,
            object_key="v1/tombstone-key",
            stream=_chunks(new_data),
            expected_size=len(new_data),
            expected_sha256=_sha256(new_data),
            content_type="text/plain",
        )


class _ControlledSupabaseBackend:
    """Stateful controlled Supabase Storage HTTP server mock enforcing no-upsert semantics."""

    def __init__(self, *, bucket: str, expected_key: str) -> None:
        self.bucket = bucket
        self.expected_key = expected_key
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.timeout_after_write_keys: set[str] = set()
        self.observed_upsert_headers: list[str | None] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization") != f"Bearer {self.expected_key}":
            return httpx.Response(403, json={"message": "Unauthorized"})

        path = request.url.path
        sign_prefix = f"/storage/v1/object/sign/{self.bucket}/"
        obj_prefix = f"/storage/v1/object/{self.bucket}/"

        if request.method == "POST" and path.startswith(sign_prefix):
            key = unquote(path[len(sign_prefix) :])
            if key not in self.objects:
                return httpx.Response(404, json={"statusCode": "404", "message": "not found"})
            return httpx.Response(
                200,
                json={"signedURL": f"/object/sign/{self.bucket}/{key}?token=ephemeral-sig"},
            )

        if not path.startswith(obj_prefix):
            return httpx.Response(404, json={"statusCode": "404", "message": "not found"})
        key = unquote(path[len(obj_prefix) :])

        if request.method == "POST":
            upsert = request.headers.get("x-upsert")
            self.observed_upsert_headers.append(upsert)
            if upsert != "false":
                return httpx.Response(400, json={"message": "x-upsert must be false"})
            if key in self.objects:
                return httpx.Response(
                    400,
                    json={
                        "statusCode": "409",
                        "error": "Duplicate",
                        "message": "The resource already exists",
                    },
                )
            self.objects[key] = (
                bytes(request.content),
                request.headers.get("content-type", "application/octet-stream"),
            )
            if key in self.timeout_after_write_keys:
                self.timeout_after_write_keys.remove(key)
                raise httpx.ReadTimeout("simulated timeout after remote store")
            return httpx.Response(200, json={"Key": f"{self.bucket}/{key}"})

        if request.method == "HEAD":
            found = self.objects.get(key)
            if found is None:
                return httpx.Response(404)
            data, ct = found
            return httpx.Response(
                200,
                headers={
                    "content-length": str(len(data)),
                    "content-type": ct,
                    "etag": '"not-a-sha256-etag"',
                },
            )

        if request.method == "GET":
            found = self.objects.get(key)
            if found is None:
                return httpx.Response(404, json={"statusCode": "404", "message": "not found"})
            data, ct = found
            return httpx.Response(
                200,
                content=data,
                headers={"content-length": str(len(data)), "content-type": ct},
            )

        if request.method == "DELETE":
            if key not in self.objects:
                return httpx.Response(404, json={"statusCode": "404", "message": "not found"})
            del self.objects[key]
            return httpx.Response(200, json={"message": "Successfully deleted"})

        return httpx.Response(405)


class _ControlledS3Client:
    """Thread-safe stateful S3 client implementing IfNoneMatch, SSE, and optional versioning."""

    def __init__(self, *, bucket: str, versioned: bool = False) -> None:
        self.bucket = bucket
        self.versioned = versioned
        self._lock = threading.Lock()
        self._versions: dict[str, list[tuple[str | None, bytes, str, str]]] = {}
        self.timeout_after_write_keys: set[str] = set()
        self.put_calls: list[dict[str, Any]] = []
        self.fail_all_puts_transient = False

    def _client_error(self, code: str, status: int) -> ClientError:
        return ClientError(
            {
                "Error": {"Code": code, "Message": code},
                "ResponseMetadata": {"HTTPStatusCode": status},
            },
            "S3Op",
        )

    def _find(
        self,
        key: str,
        version_id: str | None,
    ) -> tuple[str | None, bytes, str, str]:
        entries = self._versions.get(key, [])
        if not entries:
            raise self._client_error("NoSuchKey", 404)
        if version_id is None:
            return entries[-1]
        for entry in entries:
            if entry[0] == version_id:
                return entry
        raise self._client_error("NoSuchVersion", 404)

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            self.put_calls.append(dict(kwargs))
            if self.fail_all_puts_transient:
                raise self._client_error("ServiceUnavailable", 503)
            if kwargs["Bucket"] != self.bucket:
                raise self._client_error("NoSuchBucket", 404)
            key = str(kwargs["Key"])
            if kwargs.get("IfNoneMatch") == "*" and self._versions.get(key):
                raise self._client_error("PreconditionFailed", 412)
            body = bytes(kwargs["Body"])
            ct = str(kwargs.get("ContentType", "application/octet-stream"))
            etag = f'"{hashlib.md5(body, usedforsecurity=False).hexdigest()}"'
            vid = f"ver-{uuid4().hex[:8]}" if self.versioned else None
            self._versions.setdefault(key, []).append((vid, body, ct, etag))
            if key in self.timeout_after_write_keys:
                self.timeout_after_write_keys.remove(key)
                raise self._client_error("RequestTimeout", 408)
            result: dict[str, Any] = {"ETag": etag}
            if vid is not None:
                result["VersionId"] = vid
            return result

    def head_object(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            vid, body, ct, etag = self._find(str(kwargs["Key"]), kwargs.get("VersionId"))
            res: dict[str, Any] = {
                "ContentLength": len(body),
                "ContentType": ct,
                "ETag": etag,
            }
            if vid is not None:
                res["VersionId"] = vid
            return res

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            vid, body, ct, etag = self._find(str(kwargs["Key"]), kwargs.get("VersionId"))
            res: dict[str, Any] = {
                "Body": io.BytesIO(body),
                "ContentLength": len(body),
                "ContentType": ct,
                "ETag": etag,
            }
            if vid is not None:
                res["VersionId"] = vid
            return res

    def delete_object(self, **kwargs: Any) -> dict[str, Any]:
        with self._lock:
            key = str(kwargs["Key"])
            version_id = kwargs.get("VersionId")
            entries = self._versions.get(key, [])
            if not entries:
                return {}
            if version_id is None:
                if_match = kwargs.get("IfMatch")
                if if_match is not None and entries[-1][3] != if_match:
                    raise self._client_error("PreconditionFailed", 412)
                self._versions.pop(key, None)
            else:
                remaining = [e for e in entries if e[0] != version_id]
                if remaining:
                    self._versions[key] = remaining
                else:
                    self._versions.pop(key, None)
            return {}

    def generate_presigned_url(
        self,
        client_method: str,
        *,
        Params: dict[str, Any],
        ExpiresIn: int,
    ) -> str:
        _ = client_method
        vid = Params.get("VersionId")
        suffix = f"&versionId={vid}" if vid else ""
        return (
            f"https://{Params['Bucket']}.s3.amazonaws.com/{Params['Key']}"
            f"?X-Amz-Expires={ExpiresIn}&X-Amz-Signature=controlled-sig{suffix}"
        )


async def test_supabase_storage_conformance_and_timeout_reconciliation() -> None:
    backend = _ControlledSupabaseBackend(bucket="vault-private", expected_key="supa-secret-key")
    async with httpx.AsyncClient(transport=httpx.MockTransport(backend.handler)) as client:
        storage = SupabaseObjectStorage(
            http_client=client,
            supabase_url="https://demo.supabase.co",
            bucket="vault-private",
            service_key="supa-secret-key",
            max_object_bytes=1024,
        )
        assert "supa-secret-key" not in repr(storage)
        await run_shared_storage_conformance(
            storage,
            expect_signed_urls=True,
            expect_versioning=False,
        )
        assert backend.observed_upsert_headers and all(
            header == "false" for header in backend.observed_upsert_headers
        )

        # Timeout after remote write -> retry reconciles cleanly without overwrite.
        timeout_key = f"v1/timeout-{uuid4().hex}"
        payload = b"timeout-after-write-payload"
        sha = _sha256(payload)
        backend.timeout_after_write_keys.add(timeout_key)

        with pytest.raises(StorageTransientError):
            await storage.put(
                object_key=timeout_key,
                stream=_chunks(payload),
                expected_size=len(payload),
                expected_sha256=sha,
                content_type="application/pdf",
            )
        reconciled = await storage.put(
            object_key=timeout_key,
            stream=_chunks(payload),
            expected_size=len(payload),
            expected_sha256=sha,
            content_type="application/pdf",
        )
        assert reconciled.sha256 == sha
        assert reconciled.digest_state == DigestVerificationState.SERVER_VERIFIED


async def test_s3_storage_conformance_unversioned_versioned_and_timeout_reconciliation() -> None:
    # 1. Unversioned S3 adapter conformance + SSE/IfNoneMatch + timeout reconciliation.
    unversioned_client = _ControlledS3Client(bucket="tp-private", versioned=False)
    s3_unversioned = S3ObjectStorage(
        bucket="tp-private",
        region="ap-southeast-1",
        sse="aws:kms",
        kms_key_id="arn:aws:kms:ap-southeast-1:123456789012:key/demo",
        max_object_bytes=1024,
        supports_versioning=False,
        client=unversioned_client,
    )
    try:
        await run_shared_storage_conformance(
            s3_unversioned,
            expect_signed_urls=True,
            expect_versioning=False,
        )
        assert all(call.get("IfNoneMatch") == "*" for call in unversioned_client.put_calls)
        assert all(
            call.get("ServerSideEncryption") == "aws:kms" for call in unversioned_client.put_calls
        )
        assert all("ChecksumSHA256" in call for call in unversioned_client.put_calls)

        # Timeout after S3 persisted bytes -> retry with same key/hash reconciles winner cleanly.
        t_key = f"v1/s3-timeout-{uuid4().hex}"
        payload = b"s3-timeout-reconcile"
        sha = _sha256(payload)
        unversioned_client.timeout_after_write_keys.add(t_key)
        with pytest.raises(StorageTransientError):
            await s3_unversioned.put(
                object_key=t_key,
                stream=_chunks(payload),
                expected_size=len(payload),
                expected_sha256=sha,
                content_type="application/pdf",
            )
        reconciled = await s3_unversioned.put(
            object_key=t_key,
            stream=_chunks(payload),
            expected_size=len(payload),
            expected_sha256=sha,
            content_type="application/pdf",
        )
        assert reconciled.sha256 == sha
        assert reconciled.locator.provider_version is None
    finally:
        await s3_unversioned.close()

    # 2. Versioned S3 adapter conformance + exact non-null provider_version targeting.
    versioned_client = _ControlledS3Client(bucket="tp-versioned", versioned=True)
    s3_versioned = S3ObjectStorage(
        bucket="tp-versioned",
        region="ap-southeast-1",
        max_object_bytes=1024,
        supports_versioning=True,
        client=versioned_client,
    )
    try:
        await run_shared_storage_conformance(
            s3_versioned,
            expect_signed_urls=True,
            expect_versioning=True,
        )

        # Seed two distinct versions on the same physical key to prove exact VersionId targeting.
        v_key = f"v1/exact-ver-{uuid4().hex}"
        v1_bytes = b"version-one-content"
        v2_bytes = b"version-two-content-longer"
        stored_v1 = await s3_versioned.put(
            object_key=v_key,
            stream=_chunks(v1_bytes),
            expected_size=len(v1_bytes),
            expected_sha256=_sha256(v1_bytes),
            content_type="application/pdf",
        )
        assert stored_v1.locator.provider_version is not None
        # Add a second version directly in backend to simulate historical bucket version.
        v2_res = versioned_client.put_object(
            Bucket="tp-versioned",
            Key=v_key,
            Body=v2_bytes,
            ContentType="application/pdf",
        )
        v2_locator = ObjectLocator(
            provider=StorageProviderKind.S3,
            namespace="tp-versioned",
            object_key=v_key,
            provider_version=v2_res["VersionId"],
        )

        # Reading and statting v1 targets exact v1 bytes, NOT latest v2.
        assert (await s3_versioned.stat(stored_v1.locator)).byte_size == len(v1_bytes)
        assert (await s3_versioned.stat(v2_locator)).byte_size == len(v2_bytes)
        dl_v1 = await s3_versioned.download(
            stored_v1.locator,
            expected_size=len(v1_bytes),
            expected_sha256=_sha256(v1_bytes),
        )
        assert await read_verified_bytes(dl_v1) == v1_bytes

        # Deleting v1 removes ONLY v1 while leaving v2 completely intact.
        await s3_versioned.delete(
            stored_v1.locator,
            expected_object_key=v_key,
            expected_size=len(v1_bytes),
            expected_sha256=_sha256(v1_bytes),
        )
        with pytest.raises(StorageNotFoundError):
            await s3_versioned.stat(stored_v1.locator)
        dl_v2 = await s3_versioned.download(
            v2_locator,
            expected_size=len(v2_bytes),
            expected_sha256=_sha256(v2_bytes),
        )
        assert await read_verified_bytes(dl_v2) == v2_bytes
    finally:
        await s3_versioned.close()


async def test_storage_factory_provider_routing_and_no_silent_fallback(tmp_path: Path) -> None:
    local_settings = load_app_settings(
        env_file=None,
        storage_provider=StorageProvider.LOCAL,
        storage_local_root=tmp_path / "factory-local",
    )
    local_adapter = build_object_storage(local_settings)
    assert isinstance(local_adapter, LocalObjectStorage)

    supa_settings = load_app_settings(
        env_file=None,
        storage_provider=StorageProvider.SUPABASE,
        supabase_url="https://demo.supabase.co",
        supabase_storage_bucket="vault",
        supabase_storage_key="supa-key",
    )
    async with httpx.AsyncClient() as client:
        supa_adapter = build_object_storage(supa_settings, http_client=client)
        assert isinstance(supa_adapter, SupabaseObjectStorage)

    s3_client = _ControlledS3Client(bucket="tp-s3")
    s3_settings = load_app_settings(
        env_file=None,
        storage_provider=StorageProvider.S3,
        s3_bucket="tp-s3",
        s3_region="ap-southeast-1",
        s3_sse=S3ServerSideEncryption.AES256,
    )
    s3_adapter = build_object_storage(s3_settings, s3_client=s3_client)
    assert isinstance(s3_adapter, S3ObjectStorage)

    principal = Principal(issuer="https://auth.example.com", subject="user-switch")
    try:
        # 1. Store an object when default is LOCAL.
        svc_local_default = AuthorizedStorageService(
            adapters={
                StorageProviderKind.LOCAL: local_adapter,
                StorageProviderKind.S3: s3_adapter,
            },
            default_provider=StorageProviderKind.LOCAL,
            authorizer=_AllowAllTestAuthorizer(),
        )
        old_bytes = b"stored-before-provider-switch"
        old_stored = await svc_local_default.put(
            principal=principal,
            object_key="v1/legacy-local-doc",
            stream=_chunks(old_bytes),
            expected_size=len(old_bytes),
            expected_sha256=_sha256(old_bytes),
            content_type="application/pdf",
        )
        assert old_stored.locator.provider == StorageProviderKind.LOCAL

        # 2. Switch default_provider to S3: old locator STILL reads from LOCAL; new puts go to S3.
        svc_s3_default = AuthorizedStorageService(
            adapters={
                StorageProviderKind.LOCAL: local_adapter,
                StorageProviderKind.S3: s3_adapter,
            },
            default_provider=StorageProviderKind.S3,
            authorizer=_AllowAllTestAuthorizer(),
        )
        dl_old = await svc_s3_default.download(
            principal=principal,
            locator=old_stored.locator,
            expected_size=len(old_bytes),
            expected_sha256=_sha256(old_bytes),
        )
        assert await read_verified_bytes(dl_old) == old_bytes

        # 3. When S3 fails transiently, NEVER fall back silently to writing private files to LOCAL.
        s3_client.fail_all_puts_transient = True
        new_bytes = b"private-doc-must-not-fallback-local"
        with pytest.raises(StorageTransientError):
            await svc_s3_default.put(
                principal=principal,
                object_key="v1/no-fallback-doc",
                stream=_chunks(new_bytes),
                expected_size=len(new_bytes),
                expected_sha256=_sha256(new_bytes),
                content_type="application/pdf",
            )
        with pytest.raises(StorageNotFoundError):
            await local_adapter.stat(
                ObjectLocator(
                    provider=StorageProviderKind.LOCAL,
                    namespace="local",
                    object_key="v1/no-fallback-doc",
                )
            )
    finally:
        await s3_adapter.close()


async def test_cloud_storage_errors_sever_raw_exception_chains_and_metrics_stay_clean() -> None:
    secret_token = "SUPER_SECRET_SUPABASE_KEY_999"

    def _connect_error_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("upstream connect failed", request=request)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_connect_error_handler)
    ) as fail_client:
        supa_fail = SupabaseObjectStorage(
            http_client=fail_client,
            supabase_url="https://demo.supabase.co",
            bucket="vault-private",
            service_key=secret_token,
            max_object_bytes=1024,
        )
        with pytest.raises(StorageTransientError) as exc_info:
            await supa_fail.stat(
                ObjectLocator(
                    provider=StorageProviderKind.SUPABASE,
                    namespace="vault-private",
                    object_key="v1/test-obj",
                )
            )
        assert exc_info.value.__cause__ is None
        assert secret_token not in str(exc_info.value)

    # Collision reconciliation during Supabase put must not emit a spurious "download" metric.
    observed: list[tuple[str, str, str]] = []
    backend = _ControlledSupabaseBackend(bucket="vault-private", expected_key="supa-key")
    async with httpx.AsyncClient(transport=httpx.MockTransport(backend.handler)) as ok_client:
        supa_ok = SupabaseObjectStorage(
            http_client=ok_client,
            supabase_url="https://demo.supabase.co",
            bucket="vault-private",
            service_key="supa-key",
            max_object_bytes=1024,
            metric_observer=lambda provider, op, outcome, _dur: observed.append(
                (provider, op, outcome)
            ),
        )
        body = b"idempotent-put-metric-check"
        sha = _sha256(body)
        await supa_ok.put(
            object_key="v1/metric-check",
            stream=_chunks(body),
            expected_size=len(body),
            expected_sha256=sha,
            content_type="application/pdf",
        )
        observed.clear()
        await supa_ok.put(
            object_key="v1/metric-check",
            stream=_chunks(body),
            expected_size=len(body),
            expected_sha256=sha,
            content_type="application/pdf",
        )
        assert observed == [("supabase", "put", "existing")]

    # S3 upstream errors also sever raw botocore ClientError chains.
    class _SecretLeakyS3Client:
        def head_object(self, **_kwargs: Any) -> dict[str, Any]:
            raise ClientError(
                {
                    "Error": {
                        "Code": "InternalError",
                        "Message": "raw upstream token=AWS_SECRET_TOKEN_123",
                    },
                    "ResponseMetadata": {"HTTPStatusCode": 500},
                },
                "HeadObject",
            )

    s3_fail = S3ObjectStorage(
        bucket="tp-private",
        region="ap-southeast-1",
        client=_SecretLeakyS3Client(),
    )
    try:
        with pytest.raises(StorageTransientError) as s3_exc_info:
            await s3_fail.stat(
                ObjectLocator(
                    provider=StorageProviderKind.S3,
                    namespace="tp-private",
                    object_key="v1/test-obj",
                )
            )
        assert s3_exc_info.value.__cause__ is None
        assert "AWS_SECRET_TOKEN_123" not in str(s3_exc_info.value)
    finally:
        await s3_fail.close()


async def test_supabase_interrupted_error_response_closes_stream_and_maps_transient() -> None:
    closed_streams: list[bool] = []

    class _InterruptedErrorStream(httpx.AsyncByteStream):
        def __init__(self, request: httpx.Request) -> None:
            self._request = request
            self.closed = False

        async def __aiter__(self) -> AsyncIterator[bytes]:
            raise httpx.ReadError("simulated mid-body 503 disconnect", request=self._request)
            yield b""  # pragma: no cover

        async def aclose(self) -> None:
            self.closed = True
            closed_streams.append(True)

    def _interrupted_503_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code=503,
            stream=_InterruptedErrorStream(request),
            request=request,
        )

    secret_key = "SUPABASE_SECRET_KEY_MUST_NOT_LEAK"
    async with httpx.AsyncClient(transport=httpx.MockTransport(_interrupted_503_handler)) as client:
        storage = SupabaseObjectStorage(
            http_client=client,
            supabase_url="https://demo.supabase.co",
            bucket="vault-private",
            service_key=secret_key,
            max_object_bytes=1024,
        )
        locator = ObjectLocator(
            provider=StorageProviderKind.SUPABASE,
            namespace="vault-private",
            object_key="v1/interrupted-error-obj",
        )
        with pytest.raises(StorageTransientError) as dl_exc:
            await storage.download(locator)
        assert dl_exc.value.__cause__ is None
        assert secret_key not in str(dl_exc.value)
        assert len(closed_streams) == 1

        # Verify _verify_remote_bytes (via delete) also closes stream & maps ReadError cleanly.
        with pytest.raises(StorageTransientError) as del_exc:
            await storage.delete(
                locator,
                expected_object_key="v1/interrupted-error-obj",
                expected_size=10,
                expected_sha256=_sha256(b"0123456789"),
            )
        assert del_exc.value.__cause__ is None
        assert secret_key not in str(del_exc.value)
        assert len(closed_streams) == 2
