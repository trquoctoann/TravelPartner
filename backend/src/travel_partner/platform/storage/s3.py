from __future__ import annotations

import asyncio
import base64
import hashlib
import threading
import time
from collections.abc import AsyncIterable, AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any, TypeVar

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError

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
from travel_partner.platform.storage.local import StorageMetricObserver

_CHUNK_BYTES = 64 * 1024
_DEFAULT_CONTENT_TYPE = "application/octet-stream"
_T = TypeVar("_T")


def _extract_s3_error_info(exc: ClientError) -> tuple[str, int | None]:
    response = exc.response if isinstance(exc.response, dict) else {}
    error_info = response.get("Error", {})
    meta = response.get("ResponseMetadata", {})
    code = str(error_info.get("Code", ""))
    raw_status = meta.get("HTTPStatusCode")
    status = int(raw_status) if isinstance(raw_status, int) else None
    return code, status


def _is_s3_precondition_conflict(exc: ClientError) -> bool:
    code, status = _extract_s3_error_info(exc)
    return status in {409, 412} or code in {
        "PreconditionFailed",
        "ConditionalRequestConflict",
    }


def _map_s3_error(exc: Exception, *, operation: str) -> StorageError:
    if isinstance(exc, NoCredentialsError):
        return StoragePermissionDeniedError(f"AWS credentials are unavailable for S3 {operation}.")
    if isinstance(exc, ClientError):
        code, status = _extract_s3_error_info(exc)
        if status == 404 or code in {"NoSuchKey", "NoSuchVersion", "NotFound", "404"}:
            return StorageNotFoundError(f"S3 object or version not found during {operation}.")
        if status in {409, 412} or code in {
            "PreconditionFailed",
            "ConditionalRequestConflict",
        }:
            return StorageConflictError(f"S3 conditional precondition failed during {operation}.")
        if status in {401, 403} or code in {
            "AccessDenied",
            "Forbidden",
            "403",
            "InvalidAccessKeyId",
            "SignatureDoesNotMatch",
            "ExpiredToken",
        }:
            return StoragePermissionDeniedError(f"S3 permission denied during {operation}.")
        if status == 413 or code == "EntityTooLarge":
            return StorageTooLargeError("S3 rejected object as too large.")
        if code in {"BadDigest", "InvalidDigest", "XAmzContentSHA256Mismatch"}:
            return StorageIntegrityError("S3 rejected object due to checksum mismatch.")
        return StorageTransientError(f"S3 transient failure during {operation}.")
    if isinstance(exc, BotoCoreError):
        return StorageTransientError(f"S3 transport failure during {operation}.")
    return StorageTransientError(f"S3 operation failed during {operation}.")


class S3ObjectStorage:
    """Private S3 / S3-compatible ObjectStorage adapter using a bounded thread pool."""

    def __init__(
        self,
        *,
        bucket: str,
        region: str,
        endpoint_url: str | None = None,
        addressing_style: str = "auto",
        sse: str = "AES256",
        kms_key_id: str | None = None,
        max_object_bytes: int = 10_000_000,
        default_signed_url_ttl_seconds: int = 60,
        connect_timeout_seconds: float = 3.0,
        read_timeout_seconds: float = 10.0,
        supports_versioning: bool = False,
        max_workers: int = 4,
        client: Any | None = None,
        metric_observer: StorageMetricObserver | None = None,
    ) -> None:
        if not bucket or bucket != bucket.strip():
            raise ValueError("bucket must be a non-empty canonical string.")
        if not region or region != region.strip():
            raise ValueError("region must be a non-empty canonical string.")
        if sse == "aws:kms" and not kms_key_id:
            raise ValueError("kms_key_id is required when sse='aws:kms'.")
        if max_object_bytes <= 0:
            raise ValueError("max_object_bytes must be positive.")
        if not (1 <= default_signed_url_ttl_seconds <= 300):
            raise ValueError("default_signed_url_ttl_seconds must be within 1..300.")
        if max_workers < 1:
            raise ValueError("max_workers must be at least 1.")

        self._bucket = bucket
        self._region = region
        self._endpoint_url = endpoint_url
        self._addressing_style = addressing_style
        self._sse = sse
        self._kms_key_id = kms_key_id
        self._max_object_bytes = max_object_bytes
        self._default_signed_url_ttl_seconds = default_signed_url_ttl_seconds
        self._connect_timeout_seconds = connect_timeout_seconds
        self._read_timeout_seconds = read_timeout_seconds
        self._supports_versioning = supports_versioning
        self._client: Any | None = client
        self._client_lock = threading.Lock()
        self._metric_observer = metric_observer
        # Bounded thread pool keeps blocking boto3 SDK calls off the asyncio event loop.
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="tp-s3")
        self._capabilities = StorageCapabilities(
            supports_provider_versioning=supports_versioning,
            supports_signed_urls=True,
            supports_conditional_create=True,
            supports_conditional_delete=True,
        )

    def __repr__(self) -> str:
        return f"S3ObjectStorage(bucket={self._bucket!r}, region={self._region!r})"

    @property
    def provider(self) -> StorageProviderKind:
        return StorageProviderKind.S3

    @property
    def capabilities(self) -> StorageCapabilities:
        return self._capabilities

    @property
    def bucket(self) -> str:
        return self._bucket

    def _get_client_sync(self) -> Any:
        if self._client is not None:
            return self._client
        with self._client_lock:
            if self._client is None:
                # Uses AWS SDK default credential chain (SSO/profile/workload role); no static keys.
                config = BotoConfig(
                    region_name=self._region,
                    connect_timeout=self._connect_timeout_seconds,
                    read_timeout=self._read_timeout_seconds,
                    retries={"max_attempts": 1, "mode": "standard"},
                    s3={"addressing_style": self._addressing_style},
                )
                self._client = boto3.client(
                    "s3",
                    region_name=self._region,
                    endpoint_url=self._endpoint_url,
                    config=config,
                )
            return self._client

    async def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        return await self._offload(self._get_client_sync)

    async def _offload(self, fn: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, partial(fn, *args, **kwargs))

    def _observe(self, operation: str, outcome: str, started: float) -> None:
        if self._metric_observer is not None:
            self._metric_observer(
                self.provider.value,
                operation,
                outcome,
                max(0.0, time.perf_counter() - started),
            )

    def _validate_locator(self, locator: ObjectLocator) -> str:
        if locator.provider != StorageProviderKind.S3:
            raise StorageConflictError("Locator provider does not match S3 adapter.")
        if locator.namespace != self._bucket:
            raise StorageConflictError("Locator bucket does not match S3 adapter.")
        if locator.provider_version is not None and not self._supports_versioning:
            raise StorageUnsupportedCapabilityError(
                "Configured S3 bucket does not advertise provider object versioning."
            )
        return validate_opaque_object_key(locator.object_key)

    def _normalize_version_id(self, raw_version: Any) -> str | None:
        if not self._supports_versioning:
            return None
        if isinstance(raw_version, str) and raw_version and raw_version != "null":
            return raw_version
        return None

    async def _verify_remote_object(
        self,
        *,
        object_key: str,
        version_id: str | None,
    ) -> tuple[int, str, str, str | None, str | None]:
        """Stream S3 object bytes to verify exact size and SHA-256 without trusting ETag."""
        client = await self._get_client()
        params: dict[str, Any] = {"Bucket": self._bucket, "Key": object_key}
        if version_id is not None:
            params["VersionId"] = version_id
        try:
            response = await self._offload(client.get_object, **params)
        except Exception as exc:
            raise _map_s3_error(exc, operation="verify_remote") from None

        body = response["Body"]
        content_type = str(response.get("ContentType") or _DEFAULT_CONTENT_TYPE)
        remote_version = self._normalize_version_id(response.get("VersionId"))
        raw_etag = response.get("ETag")
        etag = str(raw_etag) if isinstance(raw_etag, str) and raw_etag else None

        def _read_and_hash() -> tuple[int, str]:
            hasher = hashlib.sha256()
            total = 0
            try:
                while True:
                    chunk = body.read(_CHUNK_BYTES)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > self._max_object_bytes:
                        raise StorageTooLargeError("Stored S3 object exceeded maximum byte cap.")
                    hasher.update(chunk)
            finally:
                close_fn = getattr(body, "close", None)
                if callable(close_fn):
                    close_fn()
            return total, hasher.hexdigest()

        try:
            size, digest = await self._offload(_read_and_hash)
        except StorageError:
            raise
        except Exception as exc:
            raise _map_s3_error(exc, operation="verify_remote") from None
        return size, digest, content_type, remote_version, etag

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
        try:
            validated_key = validate_opaque_object_key(object_key)
            validated_size = validate_expected_size(
                expected_size, max_object_bytes=self._max_object_bytes
            )
            validated_sha = validate_sha256_hex(expected_sha256)
            validated_ct = validate_content_type(content_type)

            buffer = bytearray()
            hasher = hashlib.sha256()
            async for chunk in stream:
                if not chunk:
                    continue
                if len(buffer) + len(chunk) > self._max_object_bytes:
                    raise StorageTooLargeError(
                        "Upload stream exceeded the configured maximum byte limit."
                    )
                buffer.extend(chunk)
                hasher.update(chunk)

            if len(buffer) != validated_size or hasher.hexdigest() != validated_sha:
                raise StorageIntegrityError(
                    "Uploaded bytes did not match expected size or SHA-256 checksum."
                )

            checksum_b64 = base64.b64encode(bytes.fromhex(validated_sha)).decode("ascii")
            put_kwargs: dict[str, Any] = {
                "Bucket": self._bucket,
                "Key": validated_key,
                "Body": bytes(buffer),
                "ContentType": validated_ct,
                # S3 conditional create fails with 412 PreconditionFailed if key already exists.
                "IfNoneMatch": "*",
                "ChecksumSHA256": checksum_b64,
                "ServerSideEncryption": self._sse,
            }
            if self._sse == "aws:kms" and self._kms_key_id is not None:
                put_kwargs["SSEKMSKeyId"] = self._kms_key_id

            client = await self._get_client()
            try:
                response = await self._offload(client.put_object, **put_kwargs)
            except ClientError as exc:
                if _is_s3_precondition_conflict(exc):
                    # Verify the existing winner object directly; never assume ETag == SHA-256.
                    try:
                        (
                            winner_size,
                            winner_sha,
                            winner_ct,
                            winner_version,
                            _,
                        ) = await self._verify_remote_object(
                            object_key=validated_key,
                            version_id=None,
                        )
                    except StorageNotFoundError:
                        raise StorageConflictError(
                            "Concurrent S3 object state changed; retry put."
                        ) from None
                    except StorageTooLargeError:
                        outcome = "conflict"
                        raise StorageConflictError(
                            "Object key already exists in S3 with different content."
                        ) from None

                    if winner_size != validated_size or winner_sha != validated_sha:
                        outcome = "conflict"
                        raise StorageConflictError(
                            "Object key already exists in S3 with different content."
                        ) from None

                    outcome = "existing"
                    return StoredObject(
                        locator=ObjectLocator(
                            provider=StorageProviderKind.S3,
                            namespace=self._bucket,
                            object_key=validated_key,
                            provider_version=winner_version,
                        ),
                        byte_size=winner_size,
                        sha256=winner_sha,
                        content_type=winner_ct,
                        digest_state=DigestVerificationState.SERVER_VERIFIED,
                    )
                raise _map_s3_error(exc, operation="put") from None
            except Exception as exc:
                raise _map_s3_error(exc, operation="put") from None

            version_id = self._normalize_version_id(response.get("VersionId"))
            outcome = "success"
            return StoredObject(
                locator=ObjectLocator(
                    provider=StorageProviderKind.S3,
                    namespace=self._bucket,
                    object_key=validated_key,
                    provider_version=version_id,
                ),
                byte_size=validated_size,
                sha256=validated_sha,
                content_type=validated_ct,
                digest_state=DigestVerificationState.SERVER_VERIFIED,
            )
        except StorageError:
            raise
        finally:
            self._observe("put", outcome, started)

    async def stat(self, locator: ObjectLocator) -> ObjectStat:
        started = time.perf_counter()
        outcome = "error"
        try:
            validated_key = self._validate_locator(locator)
            params: dict[str, Any] = {"Bucket": self._bucket, "Key": validated_key}
            if locator.provider_version is not None:
                params["VersionId"] = locator.provider_version

            client = await self._get_client()
            try:
                response = await self._offload(client.head_object, **params)
            except Exception as exc:
                mapped = _map_s3_error(exc, operation="stat")
                if isinstance(mapped, StorageNotFoundError):
                    outcome = "not_found"
                raise mapped from None

            try:
                byte_size = int(response.get("ContentLength", 0))
            except TypeError, ValueError:
                raise StorageTransientError("S3 returned invalid ContentLength metadata.") from None
            if byte_size < 0:
                raise StorageTransientError("S3 returned negative ContentLength metadata.")
            content_type = str(response.get("ContentType") or _DEFAULT_CONTENT_TYPE)
            outcome = "success"
            return ObjectStat(
                locator=locator,
                byte_size=byte_size,
                content_type=content_type,
                # Never treat S3 ETag as verified SHA-256.
                sha256=None,
                digest_state=DigestVerificationState.UNVERIFIED_METADATA,
                supports_provider_versioning=self._supports_versioning,
            )
        except StorageError:
            raise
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
            validated_key = self._validate_locator(locator)
            validated_sha = (
                validate_sha256_hex(expected_sha256) if expected_sha256 is not None else None
            )
            params: dict[str, Any] = {"Bucket": self._bucket, "Key": validated_key}
            if locator.provider_version is not None:
                params["VersionId"] = locator.provider_version

            client = await self._get_client()
            try:
                response = await self._offload(client.get_object, **params)
            except Exception as exc:
                mapped = _map_s3_error(exc, operation="download")
                if isinstance(mapped, StorageNotFoundError):
                    outcome = "not_found"
                raise mapped from None

            body = response["Body"]
            try:
                byte_size = max(0, int(response.get("ContentLength", 0)))
            except TypeError, ValueError:
                byte_size = expected_size if expected_size is not None else 0
            content_type = str(response.get("ContentType") or _DEFAULT_CONTENT_TYPE)

            async def _raw_s3_chunks() -> AsyncIterator[bytes]:
                try:
                    while True:
                        chunk = await self._offload(body.read, _CHUNK_BYTES)
                        if not chunk:
                            break
                        yield chunk
                except StorageError:
                    raise
                except Exception as exc:
                    raise _map_s3_error(exc, operation="download_stream") from None
                finally:
                    close_fn = getattr(body, "close", None)
                    if callable(close_fn):
                        await self._offload(close_fn)

            verified = verified_chunk_stream(
                _raw_s3_chunks(),
                max_object_bytes=self._max_object_bytes,
                expected_size=expected_size,
                expected_sha256=validated_sha,
            )
            outcome = "success"
            return ObjectDownload(
                locator=locator,
                byte_size=byte_size,
                content_type=content_type,
                expected_sha256=validated_sha,
                chunks=verified,
            )
        except StorageError:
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
            locator_key = self._validate_locator(locator)
            if locator_key != validated_key:
                outcome = "conflict"
                raise StorageConflictError(
                    "Locator object_key does not match expected logical object_key."
                )

            try:
                actual_size, actual_sha, _, _, etag = await self._verify_remote_object(
                    object_key=validated_key,
                    version_id=locator.provider_version,
                )
            except StorageNotFoundError:
                outcome = "not_found_ok"
                return
            except StorageTooLargeError:
                outcome = "conflict"
                raise StorageConflictError(
                    "Stored S3 object fingerprint does not match expected delete target."
                ) from None

            if actual_size != validated_size or actual_sha != validated_sha:
                outcome = "conflict"
                raise StorageConflictError(
                    "Stored S3 object fingerprint does not match expected delete target."
                )

            delete_params: dict[str, Any] = {"Bucket": self._bucket, "Key": validated_key}
            if locator.provider_version is not None:
                delete_params["VersionId"] = locator.provider_version
            elif etag is not None:
                delete_params["IfMatch"] = etag

            client = await self._get_client()
            try:
                await self._offload(client.delete_object, **delete_params)
            except Exception as exc:
                mapped = _map_s3_error(exc, operation="delete")
                if isinstance(mapped, StorageNotFoundError):
                    outcome = "not_found_ok"
                    return
                raise mapped from None

            outcome = "success"
        except StorageError:
            raise
        finally:
            self._observe("delete", outcome, started)

    async def create_signed_read_url(
        self,
        locator: ObjectLocator,
        *,
        ttl_seconds: int | None = None,
    ) -> SignedAccessUrl:
        started = time.perf_counter()
        outcome = "error"
        try:
            validated_key = self._validate_locator(locator)
            ttl = self._default_signed_url_ttl_seconds if ttl_seconds is None else ttl_seconds
            if isinstance(ttl, bool) or not isinstance(ttl, int) or not (1 <= ttl <= 300):
                raise ValueError("ttl_seconds must be an integer within 1..300.")

            params: dict[str, Any] = {"Bucket": self._bucket, "Key": validated_key}
            if locator.provider_version is not None:
                params["VersionId"] = locator.provider_version

            client = await self._get_client()
            try:
                url = await self._offload(
                    client.generate_presigned_url,
                    "get_object",
                    Params=params,
                    ExpiresIn=ttl,
                )
            except Exception as exc:
                raise _map_s3_error(exc, operation="sign_url") from None

            if not isinstance(url, str) or not url:
                raise StorageTransientError("S3 failed to generate a presigned URL.")
            outcome = "success"
            return SignedAccessUrl(url=url, expires_in_seconds=ttl)
        except StorageError:
            raise
        finally:
            self._observe("sign_url", outcome, started)

    async def close(self) -> None:
        client = self._client
        if client is not None:
            close_fn = getattr(client, "close", None)
            if callable(close_fn):
                await asyncio.to_thread(close_fn)
        await asyncio.to_thread(self._executor.shutdown, True, cancel_futures=True)
