from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest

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
    StorageUnsupportedCapabilityError,
    StoredObject,
    read_verified_bytes,
    validate_opaque_object_key,
)
from travel_partner.platform.storage.local import LocalObjectStorage
from travel_partner.platform.storage.service import AuthorizedStorageService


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


async def test_local_storage_rejects_symlink_escape_attempts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "private-root"
    outside = tmp_path / "outside-secret.txt"
    outside.write_bytes(b"outside-secret")

    objects_dir = root / "objects" / "v1"
    objects_dir.mkdir(parents=True, exist_ok=True)
    symlink_target = objects_dir / "linked-obj"
    try:
        symlink_target.symlink_to(outside)
    except OSError:
        # Windows without SeCreateSymbolicLinkPrivilege: simulate symlink component directly.
        symlink_target.write_bytes(b"placeholder")
        original_is_symlink = Path.is_symlink

        def _fake_is_symlink(path_self: Path) -> bool:
            if path_self == symlink_target:
                return True
            return original_is_symlink(path_self)

        monkeypatch.setattr(Path, "is_symlink", _fake_is_symlink)

    storage = LocalObjectStorage(root, max_object_bytes=1024)
    locator = ObjectLocator(
        provider=StorageProviderKind.LOCAL,
        namespace="local",
        object_key="v1/linked-obj",
    )
    with pytest.raises(StoragePermissionDeniedError):
        await storage.stat(locator)
    with pytest.raises(StoragePermissionDeniedError):
        await storage.download(locator)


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
