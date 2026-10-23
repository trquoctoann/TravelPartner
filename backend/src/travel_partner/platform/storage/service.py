from __future__ import annotations

from collections.abc import AsyncIterable, Mapping

from travel_partner.core.auth import (
    AuthorizationRequest,
    Authorizer,
    Principal,
    require_authorized,
)
from travel_partner.core.storage import (
    InMemoryLogicalKeyRegistry,
    LogicalKeyRegistry,
    ObjectDownload,
    ObjectLocator,
    ObjectStat,
    ObjectStorage,
    SignedAccessUrl,
    StorageConflictError,
    StorageProviderKind,
    StorageUnsupportedCapabilityError,
    StoredObject,
    validate_opaque_object_key,
)


class AuthorizedStorageService:
    """Application storage boundary enforcing authorization, key tombstones, and locator routing.

    New uploads always target `default_provider` without silent cross-provider fallback on failure.
    Reads, stats, deletes, and signed URLs always route to `locator.provider` so changing defaults
    never breaks existing objects.
    """

    def __init__(
        self,
        *,
        adapters: Mapping[StorageProviderKind, ObjectStorage],
        default_provider: StorageProviderKind,
        authorizer: Authorizer,
        key_registry: LogicalKeyRegistry | None = None,
    ) -> None:
        if default_provider not in adapters:
            raise ValueError(
                f"Configured default storage provider {default_provider.value!r} is not registered."
            )
        self._adapters: dict[StorageProviderKind, ObjectStorage] = dict(adapters)
        self._default_provider = default_provider
        self._authorizer = authorizer
        self._key_registry: LogicalKeyRegistry = (
            key_registry if key_registry is not None else InMemoryLogicalKeyRegistry()
        )

    @property
    def default_provider(self) -> StorageProviderKind:
        return self._default_provider

    def _adapter_for(self, provider: StorageProviderKind) -> ObjectStorage:
        adapter = self._adapters.get(provider)
        if adapter is None:
            raise StorageUnsupportedCapabilityError(
                f"Storage adapter for provider {provider.value!r} is not configured."
            )
        return adapter

    async def put(
        self,
        *,
        principal: Principal,
        object_key: str,
        stream: AsyncIterable[bytes],
        expected_size: int,
        expected_sha256: str,
        content_type: str,
    ) -> StoredObject:
        validated_key = validate_opaque_object_key(object_key)
        await require_authorized(
            self._authorizer,
            AuthorizationRequest(
                principal=principal,
                action="storage.object.put",
                resource_type="object",
                resource_id=validated_key,
            ),
        )
        existing = await self._key_registry.assert_writable(
            object_key=validated_key,
            expected_size=expected_size,
            expected_sha256=expected_sha256,
        )
        # If the logical key already lives on an earlier provider, verify against that winner
        # instead of creating a split copy on a newly switched default provider.
        target_provider = (
            existing.locator.provider
            if existing is not None and existing.locator is not None
            else self._default_provider
        )
        adapter = self._adapter_for(target_provider)
        stored = await adapter.put(
            object_key=validated_key,
            stream=stream,
            expected_size=expected_size,
            expected_sha256=expected_sha256,
            content_type=content_type,
        )
        await self._key_registry.record_active(stored)
        return stored

    async def stat(self, *, principal: Principal, locator: ObjectLocator) -> ObjectStat:
        validated_key = validate_opaque_object_key(locator.object_key)
        await require_authorized(
            self._authorizer,
            AuthorizationRequest(
                principal=principal,
                action="storage.object.stat",
                resource_type="object",
                resource_id=validated_key,
            ),
        )
        return await self._adapter_for(locator.provider).stat(locator)

    async def download(
        self,
        *,
        principal: Principal,
        locator: ObjectLocator,
        expected_size: int | None = None,
        expected_sha256: str | None = None,
    ) -> ObjectDownload:
        validated_key = validate_opaque_object_key(locator.object_key)
        await require_authorized(
            self._authorizer,
            AuthorizationRequest(
                principal=principal,
                action="storage.object.read",
                resource_type="object",
                resource_id=validated_key,
            ),
        )
        return await self._adapter_for(locator.provider).download(
            locator,
            expected_size=expected_size,
            expected_sha256=expected_sha256,
        )

    async def delete(
        self,
        *,
        principal: Principal,
        locator: ObjectLocator,
        expected_object_key: str,
        expected_size: int,
        expected_sha256: str,
    ) -> None:
        validated_key = validate_opaque_object_key(expected_object_key)
        await require_authorized(
            self._authorizer,
            AuthorizationRequest(
                principal=principal,
                action="storage.object.delete",
                resource_type="object",
                resource_id=validated_key,
            ),
        )
        if locator.object_key != validated_key:
            raise StorageConflictError(
                "Locator object_key does not match expected logical object_key."
            )
        await self._adapter_for(locator.provider).delete(
            locator,
            expected_object_key=validated_key,
            expected_size=expected_size,
            expected_sha256=expected_sha256,
        )
        await self._key_registry.mark_deleted(validated_key)

    async def create_signed_read_url(
        self,
        *,
        principal: Principal,
        locator: ObjectLocator,
        ttl_seconds: int | None = None,
    ) -> SignedAccessUrl:
        validated_key = validate_opaque_object_key(locator.object_key)
        await require_authorized(
            self._authorizer,
            AuthorizationRequest(
                principal=principal,
                action="storage.object.sign_read",
                resource_type="object",
                resource_id=validated_key,
            ),
        )
        return await self._adapter_for(locator.provider).create_signed_read_url(
            locator,
            ttl_seconds=ttl_seconds,
        )
