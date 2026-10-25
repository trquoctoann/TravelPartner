from __future__ import annotations

from typing import Any

import httpx

from travel_partner.bootstrap.config import StorageProvider, _RuntimeSharedSettings
from travel_partner.core.storage import ObjectStorage
from travel_partner.platform.storage.local import LocalObjectStorage, StorageMetricObserver
from travel_partner.platform.storage.s3 import S3ObjectStorage
from travel_partner.platform.storage.supabase import SupabaseObjectStorage


def build_object_storage(
    settings: _RuntimeSharedSettings,
    *,
    http_client: httpx.AsyncClient | None = None,
    s3_client: Any | None = None,
    s3_supports_versioning: bool = False,
    metric_observer: StorageMetricObserver | None = None,
) -> ObjectStorage:
    """Instantiate the explicitly configured ObjectStorage adapter without silent fallback."""
    if settings.storage_provider == StorageProvider.LOCAL:
        return LocalObjectStorage(
            settings.storage_local_root,
            max_object_bytes=settings.storage_max_object_bytes,
            metric_observer=metric_observer,
        )

    if settings.storage_provider == StorageProvider.SUPABASE:
        if http_client is None:
            raise RuntimeError("http_client is required when TP_STORAGE_PROVIDER=supabase.")
        if (
            settings.supabase_url is None
            or settings.supabase_storage_bucket is None
            or settings.supabase_storage_key is None
        ):
            raise RuntimeError(
                "Incomplete Supabase Storage configuration; refusing silent local fallback."
            )
        return SupabaseObjectStorage(
            http_client=http_client,
            supabase_url=settings.supabase_url,
            bucket=settings.supabase_storage_bucket,
            service_key=settings.supabase_storage_key.get_secret_value(),
            max_object_bytes=settings.storage_max_object_bytes,
            default_signed_url_ttl_seconds=settings.storage_signed_url_ttl_seconds,
            metric_observer=metric_observer,
        )

    if settings.storage_provider == StorageProvider.S3:
        if settings.s3_bucket is None or settings.s3_region is None:
            raise RuntimeError("Incomplete S3 configuration; refusing silent local fallback.")
        return S3ObjectStorage(
            bucket=settings.s3_bucket,
            region=settings.s3_region,
            endpoint_url=settings.s3_endpoint_url,
            addressing_style=settings.s3_addressing_style.value,
            sse=settings.s3_sse.value,
            kms_key_id=settings.s3_kms_key_id,
            max_object_bytes=settings.storage_max_object_bytes,
            default_signed_url_ttl_seconds=settings.storage_signed_url_ttl_seconds,
            connect_timeout_seconds=settings.http_connect_timeout_seconds,
            read_timeout_seconds=settings.http_read_timeout_seconds,
            supports_versioning=s3_supports_versioning,
            client=s3_client,
            metric_observer=metric_observer,
        )

    raise RuntimeError(f"Unsupported storage provider: {settings.storage_provider!r}.")
