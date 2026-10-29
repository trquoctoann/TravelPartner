from __future__ import annotations

import hashlib
import time
from collections.abc import AsyncIterable, AsyncIterator
from urllib.parse import quote

import httpx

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

_DEFAULT_CONTENT_TYPE = "application/octet-stream"


def _encode_object_path(bucket: str, object_key: str) -> str:
    encoded_bucket = quote(bucket, safe="")
    encoded_segments = "/".join(quote(part, safe="") for part in object_key.split("/"))
    return f"{encoded_bucket}/{encoded_segments}"


def _is_supabase_already_exists(response: httpx.Response) -> bool:
    if response.status_code == 409:
        return True
    if response.status_code != 400:
        return False
    try:
        payload = response.json()
    except Exception:
        return False
    if not isinstance(payload, dict):
        return False
    status_code = str(payload.get("statusCode", ""))
    error_name = str(payload.get("error", "")).lower()
    message = str(payload.get("message", "")).lower()
    return (
        status_code == "409"
        or "duplicate" in error_name
        or "already exists" in message
        or "duplicate" in message
    )


def _is_supabase_not_found(response: httpx.Response) -> bool:
    if response.status_code == 404:
        return True
    if response.status_code != 400:
        return False
    try:
        payload = response.json()
    except Exception:
        return False
    if not isinstance(payload, dict):
        return False
    status_code = str(payload.get("statusCode", ""))
    message = str(payload.get("message", "")).lower()
    return status_code == "404" or "not found" in message


def _map_supabase_http_error(response: httpx.Response, *, operation: str) -> StorageError:
    if _is_supabase_not_found(response):
        return StorageNotFoundError(f"Supabase storage object not found during {operation}.")
    if _is_supabase_already_exists(response):
        return StorageConflictError(f"Supabase storage object conflict during {operation}.")
    if response.status_code in {401, 403}:
        return StoragePermissionDeniedError(
            f"Supabase storage permission denied during {operation}."
        )
    if response.status_code == 413:
        return StorageTooLargeError("Supabase storage rejected object as too large.")
    if response.status_code in {408, 429} or response.status_code >= 500:
        return StorageTransientError(f"Supabase storage transient failure during {operation}.")
    return StorageTransientError(f"Supabase storage request failed during {operation}.")


class SupabaseObjectStorage:
    """Private-bucket Supabase Storage adapter over httpx with no-upsert create-only semantics."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        supabase_url: str,
        bucket: str,
        service_key: str,
        max_object_bytes: int = 10_000_000,
        default_signed_url_ttl_seconds: int = 60,
        metric_observer: StorageMetricObserver | None = None,
    ) -> None:
        if not supabase_url or not supabase_url.strip():
            raise ValueError("supabase_url must not be empty.")
        if not bucket or bucket != bucket.strip():
            raise ValueError("bucket must be a non-empty canonical string.")
        if not service_key or not service_key.strip():
            raise ValueError("service_key must not be empty.")
        if max_object_bytes <= 0:
            raise ValueError("max_object_bytes must be positive.")
        if not (1 <= default_signed_url_ttl_seconds <= 300):
            raise ValueError("default_signed_url_ttl_seconds must be within 1..300.")

        self._client = http_client
        self._base_url = supabase_url.rstrip("/")
        self._bucket = bucket
        self._service_key = service_key
        self._max_object_bytes = max_object_bytes
        self._default_signed_url_ttl_seconds = default_signed_url_ttl_seconds
        self._metric_observer = metric_observer
        self._capabilities = StorageCapabilities(
            supports_provider_versioning=False,
            supports_signed_urls=True,
            supports_conditional_create=True,
            supports_conditional_delete=False,
        )

    def __repr__(self) -> str:
        return f"SupabaseObjectStorage(bucket={self._bucket!r})"

    @property
    def provider(self) -> StorageProviderKind:
        return StorageProviderKind.SUPABASE

    @property
    def capabilities(self) -> StorageCapabilities:
        return self._capabilities

    @property
    def bucket(self) -> str:
        return self._bucket

    def _auth_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._service_key}",
            "apikey": self._service_key,
        }

    def _observe(self, operation: str, outcome: str, started: float) -> None:
        if self._metric_observer is not None:
            self._metric_observer(
                self.provider.value,
                operation,
                outcome,
                max(0.0, time.perf_counter() - started),
            )

    def _validate_locator(self, locator: ObjectLocator) -> str:
        if locator.provider != StorageProviderKind.SUPABASE:
            raise StorageConflictError("Locator provider does not match Supabase adapter.")
        if locator.namespace != self._bucket:
            raise StorageConflictError("Locator bucket does not match Supabase adapter.")
        if locator.provider_version is not None:
            raise StorageUnsupportedCapabilityError(
                "Supabase Storage adapter does not support provider object versioning."
            )
        return validate_opaque_object_key(locator.object_key)

    def _object_url(self, object_key: str) -> str:
        return f"{self._base_url}/storage/v1/object/{_encode_object_path(self._bucket, object_key)}"

    async def _verify_remote_bytes(self, locator: ObjectLocator) -> tuple[int, str, str]:
        """Stream remote bytes directly to verify size and SHA-256 without extra metrics."""
        validated_key = self._validate_locator(locator)
        request = self._client.build_request(
            "GET",
            self._object_url(validated_key),
            headers=self._auth_headers(),
        )
        try:
            response = await self._client.send(request, stream=True)
        except httpx.HTTPError:
            raise StorageTransientError(
                "Supabase storage verification download failed transiently."
            ) from None

        try:
            if not (200 <= response.status_code < 300):
                try:
                    await response.aread()
                except httpx.HTTPError:
                    raise StorageTransientError(
                        "Supabase storage verification error response interrupted transiently."
                    ) from None
                raise _map_supabase_http_error(response, operation="verify_remote")
            content_type = response.headers.get("content-type", _DEFAULT_CONTENT_TYPE)
            hasher = hashlib.sha256()
            total = 0
            try:
                async for chunk in response.aiter_bytes():
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > self._max_object_bytes:
                        raise StorageTooLargeError(
                            "Stored Supabase object exceeded maximum byte cap."
                        )
                    hasher.update(chunk)
            except httpx.HTTPError:
                raise StorageTransientError(
                    "Supabase storage verification stream interrupted transiently."
                ) from None
            return total, hasher.hexdigest(), content_type
        finally:
            await response.aclose()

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

            headers = {
                **self._auth_headers(),
                "Content-Type": validated_ct,
                # Strictly disable upsert so create-only collisions never overwrite existing bytes.
                "x-upsert": "false",
            }
            try:
                response = await self._client.post(
                    self._object_url(validated_key),
                    headers=headers,
                    content=bytes(buffer),
                )
            except httpx.HTTPError:
                outcome = "transient_error"
                raise StorageTransientError("Supabase storage upload failed transiently.") from None

            locator = ObjectLocator(
                provider=StorageProviderKind.SUPABASE,
                namespace=self._bucket,
                object_key=validated_key,
                provider_version=None,
            )

            if 200 <= response.status_code < 300:
                outcome = "success"
                return StoredObject(
                    locator=locator,
                    byte_size=validated_size,
                    sha256=validated_sha,
                    content_type=validated_ct,
                    digest_state=DigestVerificationState.SERVER_VERIFIED,
                )

            if _is_supabase_already_exists(response):
                # Re-verify existing remote winner bytes before treating collision as idempotent.
                try:
                    winner_size, winner_sha, winner_ct = await self._verify_remote_bytes(locator)
                except StorageNotFoundError:
                    raise StorageConflictError(
                        "Concurrent object creation state changed; retry put."
                    ) from None
                except StorageTooLargeError:
                    outcome = "conflict"
                    raise StorageConflictError(
                        "Object key already exists in Supabase Storage with different content."
                    ) from None
                if winner_size != validated_size or winner_sha != validated_sha:
                    outcome = "conflict"
                    raise StorageConflictError(
                        "Object key already exists in Supabase Storage with different content."
                    )
                outcome = "existing"
                return StoredObject(
                    locator=locator,
                    byte_size=winner_size,
                    sha256=winner_sha,
                    content_type=winner_ct,
                    digest_state=DigestVerificationState.SERVER_VERIFIED,
                )

            raise _map_supabase_http_error(response, operation="put")
        except StorageError:
            raise
        finally:
            self._observe("put", outcome, started)

    async def stat(self, locator: ObjectLocator) -> ObjectStat:
        started = time.perf_counter()
        outcome = "error"
        try:
            validated_key = self._validate_locator(locator)
            try:
                response = await self._client.head(
                    self._object_url(validated_key),
                    headers=self._auth_headers(),
                )
            except httpx.HTTPError:
                outcome = "transient_error"
                raise StorageTransientError("Supabase storage stat failed transiently.") from None

            if not (200 <= response.status_code < 300):
                if _is_supabase_not_found(response):
                    outcome = "not_found"
                raise _map_supabase_http_error(response, operation="stat")

            raw_length = response.headers.get("content-length", "0")
            try:
                byte_size = int(raw_length)
            except ValueError:
                raise StorageTransientError(
                    "Supabase storage returned invalid size header."
                ) from None
            if byte_size < 0:
                raise StorageTransientError("Supabase storage returned negative size header.")
            content_type = response.headers.get("content-type", _DEFAULT_CONTENT_TYPE)
            outcome = "success"
            return ObjectStat(
                locator=locator,
                byte_size=byte_size,
                content_type=content_type,
                sha256=None,
                digest_state=DigestVerificationState.UNVERIFIED_METADATA,
                supports_provider_versioning=False,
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
            request = self._client.build_request(
                "GET",
                self._object_url(validated_key),
                headers=self._auth_headers(),
            )
            try:
                response = await self._client.send(request, stream=True)
            except httpx.HTTPError:
                outcome = "transient_error"
                raise StorageTransientError(
                    "Supabase storage download failed transiently."
                ) from None

            if not (200 <= response.status_code < 300):
                try:
                    await response.aread()
                except httpx.HTTPError:
                    outcome = "transient_error"
                    raise StorageTransientError(
                        "Supabase storage error response stream interrupted transiently."
                    ) from None
                finally:
                    await response.aclose()
                if _is_supabase_not_found(response):
                    outcome = "not_found"
                raise _map_supabase_http_error(response, operation="download")

            try:
                raw_length = response.headers.get("content-length", "0")
                try:
                    byte_size = max(0, int(raw_length))
                except ValueError:
                    byte_size = expected_size if expected_size is not None else 0
                content_type = response.headers.get("content-type", _DEFAULT_CONTENT_TYPE)

                async def _raw_http_chunks() -> AsyncIterator[bytes]:
                    try:
                        async for chunk in response.aiter_bytes():
                            if chunk:
                                yield chunk
                    except httpx.HTTPError:
                        raise StorageTransientError(
                            "Supabase storage stream interrupted transiently."
                        ) from None
                    finally:
                        await response.aclose()

                verified = verified_chunk_stream(
                    _raw_http_chunks(),
                    max_object_bytes=self._max_object_bytes,
                    expected_size=expected_size,
                    expected_sha256=validated_sha,
                )
            except Exception:
                await response.aclose()
                raise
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
                actual_size, actual_sha, _ = await self._verify_remote_bytes(locator)
            except StorageNotFoundError:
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

            try:
                response = await self._client.delete(
                    self._object_url(validated_key),
                    headers=self._auth_headers(),
                )
            except httpx.HTTPError:
                outcome = "transient_error"
                raise StorageTransientError("Supabase storage delete failed transiently.") from None

            if 200 <= response.status_code < 300 or _is_supabase_not_found(response):
                outcome = "success"
                return
            raise _map_supabase_http_error(response, operation="delete")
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

            sign_url = (
                f"{self._base_url}/storage/v1/object/sign/"
                f"{_encode_object_path(self._bucket, validated_key)}"
            )
            try:
                response = await self._client.post(
                    sign_url,
                    headers=self._auth_headers(),
                    json={"expiresIn": ttl},
                )
            except httpx.HTTPError:
                outcome = "transient_error"
                raise StorageTransientError(
                    "Supabase storage signed URL generation failed transiently."
                ) from None

            if not (200 <= response.status_code < 300):
                raise _map_supabase_http_error(response, operation="sign_url")

            try:
                payload = response.json()
            except Exception:
                raise StorageTransientError(
                    "Supabase storage returned invalid sign JSON."
                ) from None
            if not isinstance(payload, dict):
                raise StorageTransientError("Supabase storage returned non-object sign JSON.")
            raw_signed = payload.get("signedURL") or payload.get("signedUrl")
            if not isinstance(raw_signed, str) or not raw_signed:
                raise StorageTransientError("Supabase storage sign response omitted signedURL.")
            if raw_signed.startswith(("https://", "http://")):
                full_url = raw_signed
            elif raw_signed.startswith("/storage/v1/"):
                full_url = f"{self._base_url}{raw_signed}"
            else:
                full_url = f"{self._base_url}/storage/v1/{raw_signed.lstrip('/')}"
            outcome = "success"
            return SignedAccessUrl(url=full_url, expires_in_seconds=ttl)
        except StorageError:
            raise
        finally:
            self._observe("sign_url", outcome, started)

    async def close(self) -> None:
        # Shared httpx.AsyncClient lifecycle is owned by the process lifespan.
        return None
